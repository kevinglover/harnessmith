# OPT-004 Codex permission and usage evidence — December 8, 2026

The additive [permission/usage binding](../harnessmith/codex_evidence.py) captures
reported permission inputs and attributable fresh-thread counter windows from
new Codex protocol journals. It is **implemented for offline qualification**;
effective permission enforcement and native usage semantics remain unqualified.
It neither launches Codex nor enables a live stage. Old observers, collectors,
trajectory schemas, captured cohorts and verdicts are unchanged.

## Pinned scope and source evidence

The binding accepts Codex `0.167.0-alpha.4.1`, executable SHA-256
`7cb8700a47be3c81bb3c5efbf2d2adc716ce3db4806e9dc992f2925f78b2b194`,
and reviewed hashes for `ThreadStartResponse`, `ThreadSettingsUpdatedNotification`,
`ThreadTokenUsageUpdatedNotification` and `TurnStartParams` from the
[December 2 capability inventory](../evaluations/opt-004/capabilities/codex-0.167.0-alpha.4.1.json).
Fresh offline schema generation on December 8 matches those pins. This is a
binding to that alpha, not stable 0.173/0.174 behavior.

Primary sources retrieved December 8, 2026:

- [Official app-server documentation](https://learn.chatgpt.com/docs/app-server):
  typed request/response and streamed thread/turn/usage boundaries. The public
  page does not establish every alpha notification or accounting behavior;
  generated installed schemas provide the version-specific shape.
- [Official permission documentation](https://learn.chatgpt.com/docs/permissions):
  profile inheritance, runtime workspace roots and platform enforcement matter;
  command sandbox network rules do not govern every tool surface.
- Installed schema generation uses only `--version` and
  `app-server generate-json-schema --experimental`. It performs no model request,
  server initialization, permission change or sandbox probe.

The current schema calls `sandbox` a legacy compatibility policy and describes
`activePermissionProfile` as provenance (an ID and optional parent). Neither
field contains the fully resolved read/write rules and carveouts. The separately
inspected `permissionProfile/list` schema exposes selectable IDs and allowed
flags, not resolved per-thread permissions. The binding therefore **does not emit
the existing contract's `permission.snapshot`** or infer filesystem grants from
these fields. Mapping a profile name or writable root directly to an effective
capability set would overstate the evidence.

## What is retained and checked

| Evidence | Implemented behavior | Limit |
| --- | --- | --- |
| Permission response | Correlates `thread/start` RPC response; retains approval policy, reviewer, cwd, active profile, runtime roots and legacy sandbox with raw backing. | Submitted/requested policy is not the observed policy. Missing optional values stay missing; no defaults or profile expansion. |
| Settings update | Retains every `thread/settings/updated` policy observation and compares inputs conservatively. | Any difference requires review; this is not a widening/narrowing classifier. Loss of a reported field, including roots omitted by a settings notification, is also a difference. |
| Turn boundaries | Requires both response and notification identity, unique requests, explicit fresh history and non-overlapping turns per thread. | Unknown inherited history, unsolicited work, stale usage and unsupported control operations fail closed. |
| Usage | Retains all raw `total` and `last` samples. Uses only the last cumulative total for each turn; subsequent windows subtract the preceding turn's final total. | First baseline is explicitly labeled an unqualified fresh-thread-zero assumption. It is not a measured zero baseline. `last` is never added to `total`. |
| Missing/reset counters | Keeps absent counters null, detects decreases against prior known readings, checks cache/reasoning subsets and delta subsets. | A missing sample cannot be repaired by treating the next cumulative reading as fresh usage. A later complete sample does not erase an earlier missing-counter finding. |
| Capture integrity | Validates journal/blob integrity, raw receive stream versus framed bytes, confirmed sends, pinned inventory identity and opted-in binding version. | Controller-owned immutable journals are the trust boundary; hashes are not remote attestation or proof of OS isolation. |

All permission observations and counter windows retain raw references, prompt,
start/end boundaries and prior-final baseline references. Duplicate identical
usage samples remain visible but are counted once. Two threads have separate
epochs and provenance. Delayed final usage may arrive after completion, but it
must precede the next turn request on that thread. Usage arriving before both
turn acknowledgments is unsupported and causes a finding rather than guessing
its attribution.

Reported counter totals are available only when all scoped lifecycle, policy and
counter checks pass. They are labeled `reported_counter_totals`, while
`effective_permissions` and `qualified_usage_totals` remain null, and
`runtime_qualified` and `launch_authorized` remain false. A `native` capture label
does not remove those limits. Synthetic samples are not runtime measurements.

Resume/fork/compaction/interrupt, turn permission overrides, approval replies,
hooks, model reroutes and unsupported tool families are rejected. Command frames
are retained as context only: this binding does not replace action, invocation,
root-read or approval-causality qualification. It cannot close P1, L1–L4 or any
workflow acceptance cell by itself.

## Using the offline inspector

Prepare a **new** `AttemptJournal` manifest before capture with:

```json
{
  "evidence_binding": "codex-permission-usage-v1",
  "mode": "mock",
  "host_version": "0.167.0-alpha.4.1",
  "binary_sha256": "7cb8700a47be3c81bb3c5efbf2d2adc716ce3db4806e9dc992f2925f78b2b194",
  "capability_sha256": "<digest of the exact inventory used>"
}
```

The inventory digest is SHA-256 of UTF-8
`json.dumps(record, sort_keys=True, separators=(",", ":"))`.
Retain the inventory as a pinned input. Use the existing `StdioCapture` protocol
journal layout for sent intents, confirmed sends, receive chunks and frames.
The inspector reads evidence; it contains no capture/launch command. The
[focused tests](../tests/test_codex_evidence.py) provide a complete credential-free
fake-process example. Existing historical journals lacking this prepared binding
marker are refused; do not retrofit them to replace frozen scores.

```sh
python3 -m harnessmith.codex_evidence \
  --capture /temporary/new-attempt \
  --capability evaluations/opt-004/capabilities/codex-0.167.0-alpha.4.1.json \
  --output /temporary/new-permission-usage-report.json
```

The output is exclusively created. Exit 0 means scoped evidence checks passed,
**not native qualification**; exit 1 saves a report with binding findings; exit 2
means capture/inventory inspection failed or output creation failed. The report
records instrumentation and journal hashes. Read-only inspection never repairs
journals or overwrites evidence. A manifest's declared identity is not executable
attestation: future live collection must perform the existing capability check
and pin the actual launched executable and every instrument before capture.

## Validation and remaining acceptance

Final validation on Python 3.9.6: **903 tests pass**, including 30 focused binding
tests; combined coverage is 85%. Ruff, mypy (71 source files), repository
schema/link checks, the 19-contract/11-package verifier, wheel/sdist build and
Twine checks pass. The built wheel contains the exact working module and its CLI
help passes outside the checkout. Development tools, build copies and outputs
are isolated under `/tmp/harnessmith-codex-evidence-2026-12-08`.

Focused positive/adversarial tests cover reported versus requested settings,
reviewer/profile/network/root input shape, granular approvals, policy changes,
separate thread baselines, response/notification order, duplicate/stale usage,
missing counters, resets hidden by null readings, delta subset contradictions,
inherited history, malformed raw JSON, missing confirmed sends, schema drift,
corrupt blobs, immutable output and a real local fake-process stdio capture.
None of those processes invokes Codex or a provider.

Next acceptance work is a resolved effective-permission source or reviewed
version/platform-specific resolver, plus non-model enforcement controls; native
confirmation of fresh counter inclusivity and completion timing; and separate
resume/fork/compaction epoch bindings. Combine these with approval/action/hook
causality and controller-death containment before any live-stage proposal.
The [completion plan](opt-004-completion-plan.md), cross-host scope and
312/330/498 ceilings remain unchanged. This increment authorizes zero live runs.
