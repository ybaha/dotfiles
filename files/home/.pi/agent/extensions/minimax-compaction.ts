/**
 * Summarize compactions with MiniMax instead of the session model.
 *
 * Pairs with extensions/idle-compact-guarded.ts (local, guarded replacement for npm:pi-idle-compact), which calls ctx.compact() and so would otherwise
 * spend the main model on summaries. Applies to every compaction (idle, /compact, auto).
 * Falls back to pi's default compaction if MiniMax is missing, errors, or returns nothing.
 * Based on examples/extensions/custom-compaction.ts, but keeps pi's normal kept-tail boundary.
 */

import { uuidv7 } from "@earendil-works/pi-ai";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { convertToLlm, serializeConversation } from "@earendil-works/pi-coding-agent";

const PROVIDER = "minimax";
const MODEL_ID = "MiniMax-M3.1-Flash";

export default function (pi: ExtensionAPI) {
	pi.on("session_before_compact", async (event, ctx) => {
		const { preparation, signal } = event;
		const { messagesToSummarize, turnPrefixMessages, tokensBefore, firstKeptEntryId, previousSummary } = preparation;

		const model = ctx.modelRegistry.find(PROVIDER, MODEL_ID);
		if (!model) return;

		const conversationText = serializeConversation(convertToLlm([...messagesToSummarize, ...turnPrefixMessages]));
		const previousContext = previousSummary ? `\n\n<previous-summary>\n${previousSummary}\n</previous-summary>` : "";

		const prompt = `You are summarizing a coding-agent conversation so work can continue from the summary alone. Do not continue the conversation; output only the summary.

Capture, as structured markdown:
1. Goals and the user's explicit instructions/constraints
2. Decisions made and why
3. Files changed or inspected, commands run, and results (verified / failed / skipped)
4. Current state of ongoing work
5. Blockers and open questions
6. Next steps
${previousContext}

<conversation>
${conversationText}
</conversation>`;

		try {
			const response = await ctx.modelRegistry.complete(
				model,
				{ messages: [{ role: "user" as const, content: [{ type: "text" as const, text: prompt }], timestamp: Date.now() }] },
				{ maxTokens: 8192, signal, cacheRetention: "none", sessionId: uuidv7() },
			);

			const summary = response.content
				.filter((c): c is { type: "text"; text: string } => c.type === "text")
				.map((c) => c.text)
				.join("\n");
			if (!summary.trim()) return;

			return { compaction: { summary, firstKeptEntryId, tokensBefore, usage: response.usage } };
		} catch (error) {
			if (!signal.aborted) {
				ctx.ui.notify(`MiniMax compaction failed (${error instanceof Error ? error.message : error}); using default`, "warning");
			}
			return;
		}
	});
}
