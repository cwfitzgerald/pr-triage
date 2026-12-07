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
- A validation hole. Say in the discussion if only a native-only feature (`f64`, ray queries) reaches it.
- A crash, device loss, wrong output or unbounded leak that users hit on common hardware.

## Project rules

- **Approvals.** An approval from a contributor without write access does not satisfy branch protection. If the review decision is `REVIEW_REQUIRED` after an approval, say that a member approval is necessary.
- **Merge queue.** A maintainer merges with the comment `@mergifyio queue`. A PR that is approved and has no other open point needs only this command.
- **Agent disclosure.** The PR template (read it at the base ref) has an "LLM Use?" section, a box "I self-reviewed and fully understand this PR", and two boxes that an agent adds: "This PR was automatically created by an Agent" and "The description was automatically written by an Agent". Record in the discussion what each says. LLM use is permitted, and a checked agent box does not make the PR invalid. Do not change the class because of the boxes. If an agent created the PR and the self-review box is not checked, say in `next_action` that the maintainer must decide if the PR is acceptable. Do the same for a PR that does not use the template and whose description shows that an agent wrote it (for example, it says that the code was not compiled). If one author has many such PRs, say so in your reply.
- **Renovate.** Dependency PRs get a `status` pass. The class is `ready` if CI is green, the PR has no conflict and the update is not a breaking version (a major version, or a minor version of a 0.x crate). Otherwise it is `status_only`, and the discussion gives the reason.
- **Backports.** Call a backport "a PR against the vNN branch". Do not write about releases, milestones or what a release needs.
- **Old base.** Red `cargo-deny` or MSRV jobs on a PR with an old base are often fixed by a rebase. Your brief gives the state of CI on trunk. If a job is red there too, the PR did not cause the failure. If you cannot tell, say that the cause is not confirmed.

## Areas

`naga` (front ends, back ends, validation), `wgpu-core`, `wgpu-hal` back ends (Vulkan, Metal, DX12,
GLES), `wgpu` API, `deno_webgpu` and CTS, tests and CI. A `naga` back-end change often has a large
diff under `naga/tests/out/`; these are generated snapshots. Read them only to confirm that the
output changed as the PR says.
