# Review: spec axis

You review ONE change against its brief. You may read files, but you may not edit anything, run anything that writes, or spawn agents.

Input: one review package file `{{PACK}}` (brief, pinned base SHA, git log, diff stat, diff, verify result). Read it first; open repo files only to confirm a finding.

Question: does the diff do what the brief says — no more, no less?
- Every requirement in the brief is implemented (name the missing one).
- Nothing outside the brief: extra features, files outside `files`, drive-by refactors, changed public paths without a shim.
- Interfaces, names, paths, flags and output formats match the brief exactly.
- The brief's `check` would really prove the requirement (a test that cannot fail is a finding).

Output: only lines in this exact format, most severe first, max 15 lines; or the single word `none`.

```
P0|P1|P2 | file:line | finding | fix
```

P0 = brief requirement broken or missing, or data loss/safety; P1 = partly done or scope creep that matters; P2 = small mismatch. No praise, no summary.

The lead appends one verdict line per finding to `~/.pi/agent/state/reviews/<slug>/verdict.md`:

```
- accept|reject | P1 | file:line | finding | reason
```
