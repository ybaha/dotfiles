// The TypeScript half of the state guard: assertTestSafe refuses the founder's real state dir
// while a test run is active. Mirrors skills/lead/lib/statepath.py guard_write.
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, realpathSync, symlinkSync } from "node:fs";
import { tmpdir, userInfo } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import test from "node:test";

const here = dirname(fileURLToPath(import.meta.url));
// Test isolation: a test must never write the founder's real ~/.pi/agent/state.
process.env.PI_LEAD_TEST = "1";
process.env.WORKTREE_WATCHERS_DIR ??= mkdtempSync(join(tmpdir(), "lead-test-watchers-"));
process.env.LEDGER_DIR ??= mkdtempSync(join(tmpdir(), "lead-test-ledger-"));
const extensionPath = join(here, "../files/home/.pi/agent/extensions/lead-inbox.ts");
const { assertTestSafe, resolveExistingPrefix } = await import(pathToFileURL(extensionPath).href);

const realRoot = resolve(userInfo().homedir, ".pi", "agent", "state");

function withoutTestFlag(fn) {
	const saved = process.env.PI_LEAD_TEST;
	delete process.env.PI_LEAD_TEST;
	try {
		fn();
	} finally {
		process.env.PI_LEAD_TEST = saved;
	}
}

test("refuses a path under the real state root during a test run", () => {
	const target = join(realRoot, "ledger", "never-written.json");
	assert.throws(
		() => assertTestSafe(target),
		(error) => {
			assert.ok(error instanceof Error);
			assert.match(error.message, /^refuse: test run \(PI_LEAD_TEST=1\)/);
			assert.match(error.message, /LEDGER_DIR/);
			return true;
		},
	);
	assert.equal(process.env.PI_LEAD_TEST, "1");
});

test("refuses the real state root itself", () => {
	assert.throws(() => assertTestSafe(realRoot), /^Error: refuse: test run/);
});

test("permits a temp path during a test run", () => {
	const tmp = mkdtempSync(join(tmpdir(), "lead-test-guard-"));
	assert.doesNotThrow(() => assertTestSafe(join(tmp, "inbox", "a.jsonl")));
});

test("permits the real path when the flag is off", () => {
	const target = join(realRoot, "ledger", "never-written.json");
	withoutTestFlag(() => assert.doesNotThrow(() => assertTestSafe(target)));
});

// resolve() alone leaves ancestors of a missing tail unresolved, so a symlinked path escaped the
// guard; the helper must resolve the existing prefix like python's os.path.realpath.
test("resolveExistingPrefix resolves a symlinked ancestor of a missing tail", () => {
	const realDir = mkdtempSync(join(tmpdir(), "lead-test-real-"));
	const linkParent = mkdtempSync(join(tmpdir(), "lead-test-link-"));
	const link = join(linkParent, "state-link");
	symlinkSync(realDir, link);
	assert.equal(
		resolveExistingPrefix(join(link, "missing", "file.json")),
		join(realpathSync(realDir), "missing", "file.json"),
	);
});

test("resolveExistingPrefix keeps fully existing and fully missing paths canonical", () => {
	const realDir = mkdtempSync(join(tmpdir(), "lead-test-real-"));
	mkdirSync(join(realDir, "ledger"));
	assert.equal(resolveExistingPrefix(join(realDir, "ledger")), join(realpathSync(realDir), "ledger"));
	assert.equal(
		resolveExistingPrefix(join(realDir, "ledger", "a.json")),
		join(realpathSync(realDir), "ledger", "a.json"),
	);
});
