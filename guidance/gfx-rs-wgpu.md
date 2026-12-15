# gfx-rs/wgpu

The maintainer who reads the triage is cwfitzgerald.

## What to look for in a review

- Correctness bugs.
- Missing validation. `wgpu-core` must validate; `wgpu-hal` does not, and trusts its caller.
- Undefined behavior that safe API can reach.
- Panics on untrusted input in `naga` and `wgpu-core`. Shaders and API calls can come from web content.
- Missing tests. `docs/testing.md` in the checkout describes the test types.
- A missing changelog entry for a change that users can see. The checklist in `.github/pull_request_template.md` at the base ref of the PR says where entries go on that branch.
- Changes that the description does not mention.

## Serious fix

Set `serious_fix` only if the PR fixes one of these:

- Undefined behavior that safe API can reach.
- A panic or a hang on untrusted input (`naga`, `wgpu-core`).
- A validation hole that web content can reach.
- A crash, device loss, wrong output or unbounded leak that users hit on common hardware.

The test is what web content can reach. A problem of the first three kinds that only native code reaches is one step below: `serious_fix` is false and `impact` is `high`. Native-only paths are, for example, a native-only feature (`f64`, ray queries, multiview) and a front end that takes no web input (SPIR-V, GLSL). Say in the discussion what reaches the problem.

## Project rules

- **Approvals.** An approval from a contributor without write access does not satisfy branch protection; `approvals[].counts` is false for it. If the review decision is `REVIEW_REQUIRED` after an approval, say that a member approval is necessary.
- **Landing.** The maintainer lands PRs with a tool that rebases, resolves conflicts that need no judgment, including changelog conflicts, moves an entry from `CHANGELOG.md` to a `changelog.d/` fragment, and queues (`@mergifyio queue`). These steps are his, not the author's: they do not count as work left, do not ask the author for them, and a PR with only such steps left is `ready` and waits on the maintainer. A conflict that needs a decision about the code is still work for the author.
- **Agent disclosure.** The PR template (read it at the base ref) has an "LLM Use?" section, a box "I self-reviewed and fully understand this PR", and two boxes that an agent adds: "This PR was automatically created by an Agent" and "The description was automatically written by an Agent". The `agent_disclosure` fact reads these boxes. Add an **LLM use** bullet only for what the author states beyond it, as a fact and in a few words. A missing template is not LLM use. LLM use is permitted. Do not change the class because of agent authorship, and do not make it a finding, a question for the maintainer or a part of `next_action`. Judge the code.
- **Renovate.** Dependency PRs get a `status` pass. The class is `ready` if CI is green, the PR has no conflict and the update is not a breaking version (a major version, or a minor version of a 0.x crate). Otherwise use judgment; if the cause is not known, the class is `status_only`. The discussion gives the reason.
- **Backports.** Call a backport "a PR against the vNN branch". Do not write about releases, milestones or what a release needs; the maintainer plans releases elsewhere.
- **Old base.** Red `cargo-deny` or MSRV jobs on a PR with an old base are often fixed by a rebase. Your brief gives the state of CI on trunk. If a job is red there too, the PR did not cause the failure. If you cannot tell, say that the cause is not confirmed.

## Areas

`naga` (front ends, back ends, validation), `wgpu-core`, `wgpu-hal` back ends (Vulkan, Metal, DX12,
GLES), `wgpu` API, `deno_webgpu` and CTS, tests and CI. A `naga` back-end change often has a large
diff under `naga/tests/out/`; these are generated snapshots. Read them only to confirm that the
output changed as the PR says.
