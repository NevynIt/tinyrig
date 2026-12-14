# TinyRig proposed improvements

Maintainer proposal O001, prepared by Continuous Improvement against release commit `a36beff`. The [operator walkthrough](../guide/README.md#authorize-the-change) describes how to confirm an approval in Inbox today.

**Decision:** Prioritize an Inbox receipt for explicit work authorization. Keep it separate from task progress and acceptance. Defer broader delivery status and retry changes unless follow-up checks show that the receipt and recovery guidance are insufficient.

## First priority: confirm approval without implying work started

**Operator journey.** An operator asks or steers in Inbox, then explicitly authorizes a defined scope. Immediately after sending, they need to know whether approval was recorded, which objective to follow, and whether it is safe to try again. Approval is not Strategist delivery, assignment, or acceptance.

**Baseline behavior and evidence.** The UX seat traced the request through `tinyrig/engine.py`, `tinyrig/inbox.py`, and `tinyrig/static/inbox.js` at `a36beff`. The engine records the objective and queues the Strategist message in one transaction. It returns the objective ID and prefixes the history entry with `Approved work` and the ID. The POST handler returns HTTP 204. After a successful POST, the browser clears the form and shows a generic confirmation. If the response is lost after the transaction commits, the draft can still appear with authorization checked. Resending could authorize the same scope again.

**Why first.** This is the boundary between discussion and permission to act. The generic confirmation recurs on every Inbox approval; the frequency of refresh failures, lost responses, and duplicate approvals is unknown. A duplicate could lead to parallel planning or conflicting work. [Earlier release acceptance](../acceptance.md#initial-release-acceptance) verified a durable Inbox approval and a live workflow, not these failure branches. UX and Continuous Improvement inspected the baseline source; we did not reproduce either failure in a live browser, count incidents, or test a patch.

**Smallest proposed change.** Use the existing engine result to show an immediate receipt such as “Approval recorded: O123. Message queued for the Strategist.” Keep it visible if history refresh fails, and make the refresh error separate. An unchecked send must not look like an approval. When an authorized POST has no reliable outcome, say so plainly and direct the operator to check refreshed history or `tinyrig objective list` for the submitted scope before resending. Preserve the draft in that case, but do not label it unsent or automatically retry. Keep the existing approval/queue transaction and explicit opt-in unchanged.

**Effort and trade-off.** Start with a small-to-moderate change to the POST response and Inbox status handling, plus focused server/browser checks. This uses existing recorded data; it needs no new task dashboard, persisted delivery model, or database migration. It improves confirmation and recovery but does not guarantee exactly-once submission. Consider stronger retry protection only if checks or operating evidence show that operators cannot reconcile reliably. Keep task and delivery diagnosis on the [existing operator paths](../operations.md#assign-and-verify-work).

**Observable acceptance for a future change.** In a disposable instance, compare what the operator sees with `tinyrig objective list` before and after each case:

| Case | Pass if |
| --- | --- |
| Authorized send succeeds; history refresh fails | Exactly one new objective exists. Its ID is visible without a successful refresh. The UI distinguishes the recorded approval from the failed refresh and does not claim delivery, task start, or acceptance. |
| Objective commits; POST response is lost | The UI says the outcome is unknown, keeps the draft, and gives a check-before-resend action. An operator following that action finds the matching approval, does not resend, and leaves exactly one new objective. No client retry occurs. |
| POST fails before commit | The UI does not claim approval; after reconciling and finding no new objective, the operator can deliberately retry and get one recorded approval. |
| Unchecked discussion send | An ordinary send is confirmed without an objective ID or approval wording, and the objective count does not change. |

Have a first-time operator follow the prompts in both ambiguous-failure drills without coaching. Count duplicate approvals and note whether they can locate the record and explain that “queued” is not “started.” These are proposed checks, not results.
