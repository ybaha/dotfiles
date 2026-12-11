import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";

const here = dirname(fileURLToPath(import.meta.url));
const extensionPath = join(here, "../files/home/.pi/agent/extensions/lead-inbox.ts");
const {
	countOpenLedger,
	formatFooterCounts,
	resolveMainRepoProject,
	summarizeCounts,
} = await import(extensionPath);

test("countOpenLedger counts open need and only-you only", () => {
	assert.equal(countOpenLedger(undefined), 0);
	assert.equal(
		countOpenLedger({
			items: [
				{ kind: "need", status: "open" },
				{ kind: "only-you", status: "open" },
				{ kind: "need", status: "answered" },
				{ kind: "decided", status: "open" },
			],
		}),
		2,
	);
});

test("formatFooterCounts omits zeros", () => {
	assert.equal(formatFooterCounts({ needYou: 0, running: 0, ready: 0 }), undefined);
	assert.equal(formatFooterCounts({ needYou: 2, running: 0, ready: 1 }), "2 need you · 1 ready");
});

test("summarizeCounts combines inbox needs and ledger", () => {
	const text = summarizeCounts({
		slugs: ["a", "b"],
		workerState: (slug) => (slug === "a" ? "working" : "idle"),
		inboxFlags: () => ({ done: true, needs: false }),
		seen: {},
		ledgerNeedYou: 1,
	});
	assert.equal(text, "1 need you · 1 running · 2 ready");
});

test("bad ledger JSON tolerated via countOpenLedger", () => {
	assert.equal(countOpenLedger({ items: null }), 0);
});

test("resolveMainRepoProject from repo and linked worktree", () => {
	const root = mkdtempSync(join(tmpdir(), "lead-footer-"));
	try {
		execFileSync("git", ["init", "-q", "-b", "main"], { cwd: root });
		writeFileSync(join(root, "marker"), "1");
		execFileSync("git", ["add", "marker"], { cwd: root });
		execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c"], { cwd: root });
		const mainName = resolveMainRepoProject(root);
		assert.equal(mainName, root.split("/").pop());

		execFileSync("git", ["branch", "wt"], { cwd: root });
		const wt = mkdtempSync(join(tmpdir(), "lead-footer-wt-"));
		execFileSync("git", ["worktree", "add", "-q", wt, "wt"], { cwd: root });
		assert.equal(resolveMainRepoProject(wt), mainName);
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
});
