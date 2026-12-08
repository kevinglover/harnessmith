# OPT-004 capability refresh — December 2, 2026

The installed Codex pin is refreshed and a reusable offline drift checker is
implemented. This removes a manual, stale inventory step from O1; it does not
qualify the native collector or demonstrate a skill efficiency gain. The
[completion plan](opt-004-completion-plan.md) and all required cells remain intact.

## New record and comparison

The [new inventory](../evaluations/opt-004/capabilities/codex-0.167.0-alpha.4.1.json)
records `codex-cli 0.167.0-alpha.4.1`, SHA-256
`7cb8700a47be3c81bb3c5efbf2d2adc716ce3db4806e9dc992f2925f78b2b194`.
The binary changed since the December 1 weekly observation of
`0.167.0-alpha.3.2`; the release channel is still distinct from stable 0.172.0.
Repository base: `555711877a00aa29dd03ba35e2a9b4192aa91166`. Implementation is
uncommitted at this checkpoint. The inventory also pins the capture module's
SHA-256 and retains the exact successful command outputs and warnings.

The original [0.164 inventory](../evaluations/opt-004/capabilities/codex-0.164.0-alpha.11.1.json)
is preserved. Both cover the same 14 schema files and selected JSON pointers.
Nine whole-file hashes differ from that old pin. The
[saved comparison](../evaluations/opt-004/capabilities/codex-2026-12-02-comparison.json)
retains before/after hashes and JSON changes. Only two retained excerpt groups
differ:

| Selected schema | Exact observed change | Qualification implication |
| --- | --- | --- |
| `v2/HookStartedNotification.json` | `HookRunSummary.properties.sourcePath.$ref`: `AbsolutePathBuf` → `LegacyAppPathString`; the current referenced definition is a string. | Review path interpretation for the actual transport. The old excerpt omitted the definition; the reference-name change alone cannot establish a semantic widening or equivalent enforcement. |
| `v2/TurnStartParams.json` | The `audio` input variant moves its required URL into an `anyOf` accepting `url` or `fileId`; only `type` remains unconditionally required. | Keep audio input and explicit `skill` input separate. The bounded observer still accepts the same explicit skill evidence; audio-input representation is not proof of skill invocation. |

Seven changed whole files have unchanged retained excerpts. They remain drift,
not proven compatibility. Version 1 did not retain all referenced definitions,
so the comparison explicitly reports that reference coverage is unavailable.
Version 2 adds the complete transitive local `$ref` closure for its selections,
including cycles. Future snapshots can compare that wider scope directly.

An additional comparison used the December 1 temporary generated schemas after
checking their hashes against that weekly evidence. Only `ClientRequest.json`
has a different whole-file hash; its selected excerpts and reachable definitions
match. The change lies outside this selected view and is not classified as safe
or breaking. This supplemental comparison does not rewrite the older inventory
or qualify the installed host.

## Reproducible commands

Use an explicit executable path and observation date. Capture runs only
`--version` and `app-server generate-json-schema --experimental`; it never
initializes the server, starts a thread, invokes a model or changes permissions.
Generated schemas live in an automatically cleaned temporary directory. Each
command has a 30-second timeout. The executable hash is checked before and after
capture, and warnings are retained.

```sh
python -m harnessmith.codex_capability capture \
  --record evaluations/opt-004/capabilities/codex-0.164.0-alpha.11.1.json \
  --binary /absolute/path/to/codex \
  --date 2026-12-02 \
  --output /temporary/directory/new-capability.json

python -m harnessmith.codex_capability compare \
  evaluations/opt-004/capabilities/codex-0.164.0-alpha.11.1.json \
  evaluations/opt-004/capabilities/codex-0.167.0-alpha.4.1.json

python -m harnessmith.codex_capability check \
  --record evaluations/opt-004/capabilities/codex-0.167.0-alpha.4.1.json \
  --binary /absolute/path/to/codex \
  --date 2026-12-02
```

`capture` refuses an existing output path. `compare` reads two records without
executing either record's commands. `check` captures the specified installed
executable again and compares it to the record. Exit codes are **0** for a
successful capture or exact match, **1** for drift and **2** for invalid or failed
inspection. Comparison JSON includes identities, before/after file hashes and
changes relative to the retained excerpt/reference dictionaries. A changed
selection scope cannot produce an exact match. Missing files/pointers, escaping
paths and unresolved/external references fail inspection rather than disappearing
from evidence. This tool is an explicit maintenance check; it is not wired in as
a native-launch authorization mechanism. `native_stage.py` remains mock-only.

## Validation and remaining work

Focused tests cover drift in definitions reached through unchanged references,
unselected whole-file changes, binary/version changes, changed selection scope,
v1 coverage gaps, cyclic references, missing/external references, unsafe paths,
failed/timed-out commands and preservation of existing output files. Synthetic
command tests verify the two permitted command forms. Real offline capture and
a second check of the installed binary pass; comparing against the old pin
returns drift as expected.

Validation on Python 3.9.6: the initial 873-test coverage run passed, including
11 new capability tests and the optional schema tests. A subsequent full run
reported one intermittent `PermissionError` from the existing transport test's
`os.killpg` cleanup. The affected transport suite and capability suite then
passed together (21 tests); the cleanup failure is retained as a qualification
limitation, not suppressed or reclassified. Combined coverage is 85% (75%
required). Ruff, mypy (70 source files), repository schema/link checks, the
19-contract/11-package verifier, wheel/sdist build and Twine checks pass. The
built wheel exposes the new module command. Development dependencies and build
outputs were isolated under `/tmp/harnessmith-optimization-2026-12-02`.

The new snapshot remains `runtime_qualified: false` and `launch_authorized:
false`. It supplies schema evidence for follow-up binding work only. Effective
permissions, whole-trajectory usage, resume/fork/compaction, implicit discovery,
hook execution, controller-death containment and Claude/Cursor access still need
qualification. JSON versus YAML metadata loader precedence is not resolved by
this protocol inventory. No historical runtime score was changed, and no new
token, latency, cost or quality improvement is claimed.
