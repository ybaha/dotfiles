// Integration dry run: real report.sh + ledger + the extension's wake engine, temp state only.
// A 2-worker group: the first done must not wake the lead, the second must wake it once.
// Run: timeout 60 node tests/lead-wake-dryrun.mjs   (exit 1 on any mismatch)
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
// Test isolation: a test must never write the founder's real ~/.pi/agent/state.
process.env.PI_LEAD_TEST = "1";
process.env.WORKTREE_WATCHERS_DIR ??= mkdtempSync(join(tmpdir(), "lead-test-watchers-"));
process.env.LEDGER_DIR ??= mkdtempSync(join(tmpdir(), "lead-test-ledger-"));
const scripts = join(here, "../files/home/.pi/agent/skills/lead/scripts");
const lib = join(here, "../files/home/.pi/agent/skills/lead/lib");
const base = mkdtempSync(join(tmpdir(), "lead-wake-dryrun-"));
const state = join(base, "state");
const ledgerDir = join(base, "ledger");
mkdirSync(state);
mkdirSync(ledgerDir);
process.env.WORKTREE_WATCHERS_DIR = state;
process.env.LEDGER_DIR = ledgerDir;
delete process.env.LEAD_AUTOWAKE;
const env = { ...process.env };
const LEAD = "t1";

const { createWakeEngine } = await import(pathToFileURL(join(here, "../files/home/.pi/agent/extensions/lead-inbox.ts")).href);

const git = (...args) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@t", ...args], { env, encoding: "utf-8" });
const ledger = (...args) => execFileSync("python3", [join(lib, "ledger.py"), "--project", "demo", ...args], { env, encoding: "utf-8" });
writeFileSync(join(ledgerDir, "demo.json"), JSON.stringify({ project: "demo", next_id: 1, items: [] }));
for (const slug of ["api", "web"]) {
	const wt = join(base, slug);
	git("init", "-q", "-b", "master", wt);
	git("-C", wt, "commit", "-q", "--allow-empty", "-m", "base");
	git("-C", wt, "commit", "-q", "--allow-empty", "-m", `${slug} work`);
	writeFileSync(join(state, `${slug}.json`), JSON.stringify({
		slug, terminal: "t9", worktreePath: wt, base: "master~1", repoRoot: "/x/demo",
		lead: { terminal: LEAD, cwd: base }, group: "phase1", next: false, ledgerProject: "demo",
	}));
	ledger("add", "running", `worker ${slug} running (group phase1)`, "--ref", slug);
}

let offset = 0;
const sent = [];
const engine = createWakeEngine({ now: () => Date.now() / 1000 + offset, send: (d) => sent.push(d), notify: () => {} });
engine.start(LEAD, { isIdle: () => true, hasPendingMessages: () => false, ui: { getEditorText: () => "" } });
const regs = () => readdirSync(state).filter((f) => f.endsWith(".json")).map((f) => JSON.parse(readFileSync(join(state, f), "utf-8")));
const seen = () => {
	try {
		return JSON.parse(readFileSync(join(state, "inbox-seen", `${LEAD}.json`), "utf-8"));
	} catch {
		return {};
	}
};
const tick = (label) => {
	const d = engine.tick(regs(), seen());
	console.log(`  tick ${label}: ${d.reason}${d.wake ? " → WAKE" : ""} (sent so far: ${sent.length})`);
	return d;
};
const report = (slug, text) => {
	const out = execFileSync(join(scripts, "report.sh"), ["done", text], { cwd: join(base, slug), env, encoding: "utf-8" });
	console.log(`$ (in ${slug}) report.sh done "${text}"\n  ${out.trim()}`);
};

try {
	console.log("# 1. first worker of group phase1 reports done");
	report("api", "API endpoints done, tests green");
	tick("+0s");
	offset = 120;
	assert.equal(tick("+120s").reason, "nothing");
	assert.equal(sent.length, 0);

	console.log("# 2. second (last) worker of the group reports done");
	report("web", "web UI wired to the API");
	assert.equal(tick("+120s").reason, "coalescing");
	offset = 150;
	assert.equal(tick("+150s").reason, "coalescing");
	offset = 181;
	assert.equal(tick("+181s").wake, true);
	offset = 400;
	assert.equal(tick("+400s").reason, "nothing");
	assert.equal(sent.length, 1);

	console.log("# hidden wake message (display:false, followUp, triggerTurn):");
	console.log(sent[0].replace(/^/gm, "  | "));
	console.log("# inbox-seen cursor:", JSON.stringify(seen()));
	const items = JSON.parse(ledger("ls", "--json"));
	console.log("# ledger:", items.map((i) => `#${i.id} ${i.kind}/${i.status} ref=${i.ref}`).join(", "));
	assert.deepEqual(items.map((i) => i.status), ["done", "done"]);
	console.log("dry run OK: first done → no wake, last of group → exactly one wake");
} finally {
	rmSync(base, { recursive: true, force: true });
}
