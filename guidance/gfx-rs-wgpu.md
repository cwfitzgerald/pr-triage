# gfx-rs/wgpu

The maintainer who reads the triage is cwfitzgerald.

## What to look for in a review

- Correctness bugs.
- Missing validation. `wgpu-core` must validate; `wgpu-hal` does not, and trusts its caller.
- Undefined behavior that safe API can reach.
- Panics on untrusted input in `naga` and `wgpu-core`. Shaders and API calls can come from web content.

Missing tests and missing changelog entries are not findings.

## Serious fix

Set `serious_fix` only if the PR fixes one of these:

- Undefined behavior that safe API can reach.
- A panic or a hang on untrusted input (`naga`, `wgpu-core`).
- A validation hole that web content can reach.
- A crash, device loss, wrong output or unbounded leak that users hit on common hardware.

The test is what web content can reach. A problem of the first three kinds that only native code reaches is one step below: `serious_fix` is false. Native-only paths are, for example, a native-only feature (`f64`, ray queries, multiview) and a front end that takes no web input (SPIR-V, GLSL). The `serious_fix` reason names the problem that the diff fixes.

## Project rules

- **Approvals.** An approval from a contributor without write access does not satisfy branch protection; `approvals[].counts` is false for it. If the review decision is `REVIEW_REQUIRED` after such an approval, the need is `review`, and `why` says that a member approval is necessary.
- **Landing.** The maintainer lands PRs with a tool that rebases, resolves conflicts that need no judgment, including changelog conflicts, moves an entry from `CHANGELOG.md` to a `changelog.d/` fragment, and queues (`@mergifyio queue`). These steps are his, not the author's: do not ask the author for them. A PR with only these steps left has need `merge` if it is approved, else `review`. A conflict that needs a decision about the code is still work for the author.
- **Agent disclosure.** The PR template has an "LLM Use?" section and boxes that an agent adds. LLM use is permitted. Make a finding only if the disclosure rule of the project blocks the merge. Judge the code.
- **Version bumps.** A dependency or CI action update is trivial at any version if it changes no code other than version numbers and lock files. CI shows a problem.
- **Backports.** Call a backport "a PR against the vNN branch". Do not write about releases, milestones or what a release needs; the maintainer plans releases elsewhere.

## Areas

`naga` (front ends, back ends, validation), `wgpu-core`, `wgpu-hal` back ends (Vulkan, Metal, DX12,
GLES), `wgpu` API, `deno_webgpu` and CTS, tests and CI. A `naga` back-end change often has a large
diff under `naga/tests/out/`; these are generated snapshots. Read them only to confirm that the
output changed as the PR says.
