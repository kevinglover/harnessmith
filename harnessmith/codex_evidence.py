"""Additive, offline Codex permission/usage evidence binding.

Reported settings are not effective permission sets. Counter windows are not
qualified runtime measurements. No host process, model or historical grader is
invoked here; old observers/contracts remain unchanged.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import sys

from .codex_capability import compare
from .codex_native_observer import COUNTERS
from .native_capture import recover_attempt

INSTRUMENTATION = "codex-permission-usage-v1"
HOST_VERSION = "0.167.0-alpha.4.1"
BINARY_SHA256 = "7cb8700a47be3c81bb3c5efbf2d2adc716ce3db4806e9dc992f2925f78b2b194"
SCHEMA_PINS = {
    "v2/ThreadStartResponse.json": "d98f3ee79c052e04fda92f60028249e6685389a017bf190b6c2c418d06533375",
    "v2/ThreadTokenUsageUpdatedNotification.json": "aba4f6c7e4a19b2b842c08ee793b57000c07dafd57b922ad0d8e7c76609108c2",
    "v2/ThreadSettingsUpdatedNotification.json": "5e0f512bcca5fbf3cfea9f13574928ad26e790d5bc765ea92cd024a7ac96f86e",
    "v2/TurnStartParams.json": "d13cb408b906669e8d3e8694b42148a75180d4dcd0eeac6867271add8dfa1864",
}
LIFECYCLE = {"thread/resume", "thread/fork", "thread/compact/start", "turn/interrupt"}
PERMISSION_KEYS = {"approvalPolicy", "approvalsReviewer", "sandboxPolicy", "permissions",
                   "permissionProfile", "cwd", "runtimeWorkspaceRoots"}


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("nonempty identity required")
    return value


def _rpc(value):
    if type(value) not in (str, int) or value == "":
        raise ValueError("invalid RPC identity")
    return json.dumps(value)


def _counters(total):
    if not isinstance(total, dict):
        raise ValueError("usage total must be an object")
    values = {key: total.get(native) for key, native in COUNTERS.items()}
    for value in values.values():
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError("invalid counter")
    _subsets(values)
    return values


def _subsets(values):
    for parent, children in (("input_tokens", ("cached_input_tokens", "cache_write_input_tokens")),
                             ("output_tokens", ("reasoning_output_tokens",))):
        if values[parent] is not None and all(values[k] is not None for k in children):
            if sum(values[k] for k in children) > values[parent]:
                raise ValueError("counter subset exceeds total")


def _reported_policy(value, sandbox_key):
    """Retain native fields without filling defaults or resolving profile paths."""
    policy = value["approvalPolicy"]
    if isinstance(policy, str):
        if policy not in {"never", "on-request", "untrusted"}:
            raise ValueError("unknown approval policy")
    elif isinstance(policy, dict) and set(policy) == {"granular"}:
        flags = policy["granular"]
        required = {"mcp_elicitations", "rules", "sandbox_approval"}
        if (not isinstance(flags, dict) or not required <= set(flags)
                or not set(flags) <= required | {"request_permissions", "skill_approval"}
                or any(type(v) is not bool for v in flags.values())):
            raise ValueError("invalid granular approval policy")
    else:
        raise ValueError("invalid approval policy")
    if value["approvalsReviewer"] not in {"user", "auto_review", "guardian_subagent"}:
        raise ValueError("unknown approval reviewer")
    sandbox = value[sandbox_key]
    if not isinstance(sandbox, dict) or sandbox.get("type") not in {
            "readOnly", "workspaceWrite", "externalSandbox", "dangerFullAccess"}:
        raise ValueError("unknown legacy sandbox")
    permitted = {"type"}
    if sandbox["type"] in {"readOnly", "workspaceWrite", "externalSandbox"}:
        permitted.add("networkAccess")
    if sandbox["type"] == "workspaceWrite":
        permitted.update({"writableRoots", "excludeSlashTmp", "excludeTmpdirEnvVar"})
    if not set(sandbox) <= permitted:
        raise ValueError("unknown legacy sandbox field")
    for key in ("excludeSlashTmp", "excludeTmpdirEnvVar", "networkAccess"):
        if key in sandbox:
            if key == "networkAccess" and sandbox["type"] == "externalSandbox":
                if sandbox[key] not in {"restricted", "enabled"}:
                    raise ValueError("invalid external network access")
            elif type(sandbox[key]) is not bool:
                raise ValueError("invalid sandbox boolean")
    for roots in (sandbox.get("writableRoots", []), value.get("runtimeWorkspaceRoots", [])):
        if not isinstance(roots, list) or any(not isinstance(p, str) or not p.startswith("/") for p in roots):
            raise ValueError("absolute workspace roots required")
    profile = value.get("activePermissionProfile")
    if profile is not None:
        _text(profile["id"])
        if profile.get("extends") is not None:
            _text(profile["extends"])
    return copy.deepcopy(dict(approval_policy=policy, reviewer=value["approvalsReviewer"],
        cwd=_text(value["cwd"]), legacy_sandbox=sandbox, active_profile=profile,
        runtime_workspace_roots=value.get("runtimeWorkspaceRoots")))


class CodexEvidence:
    """Reduce freshly captured frames; retain every sample and unknown counter.

    Input order is transport order. Errors poison the report, even if a caller
    catches the exception. There is deliberately no permission.snapshot output.
    """

    def __init__(self, capability, *, mode):
        if mode not in {"mock", "native"}:
            raise ValueError("explicit capture mode required")
        # Compare validates inventory shape. Binding selection is narrower than
        # capability capture; changes require a new reviewed binding version.
        compare(capability, capability)
        pins = {r["schema_file"]: r["sha256"] for r in capability["schema_evidence"]}
        if (capability["inventory_version"] != 2 or capability["cli_version"] != HOST_VERSION
                or capability["binary_sha256"] != BINARY_SHA256
                or any(pins.get(k) != v for k, v in SCHEMA_PINS.items())):
            raise ValueError("unsupported host/schema identity")
        self.mode = mode
        self.pending: dict = {}
        self.request_ids = set()
        self.announced: dict = {}
        self.threads: dict = {}
        self.turns: dict = {}
        self.permissions: list = []
        self.samples: list = []
        self.findings: list = []
        self.elapsed = -1
        self.closed = False
        self.poisoned = False

    def observe(self, direction, message, raw_ref, elapsed_ms):
        if self.closed or self.poisoned:
            raise ValueError("binding is finalized or failed")
        try:
            _text(raw_ref)
            if type(elapsed_ms) is not int or elapsed_ms < self.elapsed:
                raise ValueError("invalid observation clock")
            self.elapsed = elapsed_ms
            if not isinstance(message, dict) or direction not in {"send", "receive"}:
                raise ValueError("invalid frame")
            self._observe(direction, message, raw_ref)
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            self.poisoned = True
            self.findings.append(dict(code="binding-error", raw_ref=raw_ref, reason=str(exc)))
            raise ValueError(str(exc)) from exc

    def _policy(self, thread, value, key, reference, source):
        policy = _reported_policy(value, key)
        previous = next((p for p in reversed(self.permissions) if p["thread_id"] == thread), None)
        # Exact comparison is intentionally conservative. A reviewer, cwd,
        # profile or temp-root change cannot be silently treated as narrowing.
        changed = previous is not None and previous["reported"] != policy
        self.permissions.append(dict(thread_id=thread, raw_ref=reference, source=source,
            reported=policy, changed=changed, effective_permissions=None,
            limitation="legacy summary/profile identity does not resolve effective permissions"))
        if changed:
            self.findings.append(dict(code="permission-change", raw_ref=reference,
                                      reason="reported permission inputs changed; review required"))

    def _observe(self, direction, message, reference):
        method = message.get("method")
        params = message.get("params", {})
        if direction == "send":
            if method in LIFECYCLE:
                raise ValueError("resume/fork/compaction/interrupt accounting is unqualified")
            if method not in {"initialize", "initialized", "thread/start", "turn/start"}:
                raise ValueError("unsupported outbound method or approval reply")
            if method == "initialized":
                if "id" in message:
                    raise ValueError("initialized must be a notification")
                return
            key = _rpc(message.get("id"))
            if key in self.request_ids:
                raise ValueError("reused client request identity")
            self.request_ids.add(key)
            self.pending[key] = dict(method=method, params=copy.deepcopy(params), raw_ref=reference)
            if method == "turn/start":
                thread = params["threadId"]
                state = self.threads[thread]
                if thread not in self.announced or state["pending"] is not None:
                    raise ValueError("thread not announced or overlapping turn request")
                if any(params.get(k) is not None for k in PERMISSION_KEYS):
                    raise ValueError("turn permission override lacks a confirmed policy binding")
                old = state["latest"]
                if old is not None and not self.turns[(thread, old)]["complete"]:
                    raise ValueError("overlapping turn")
                if not isinstance(params.get("input"), list) or not params["input"]:
                    raise ValueError("task input required")
                state["pending"] = key
            return
        if method is None:
            request = self.pending.pop(_rpc(message.get("id")))
            if "error" in message or not isinstance(message.get("result"), dict):
                raise ValueError("host request failed")
            result = message["result"]
            if request["method"] == "thread/start":
                thread = _text(result["thread"]["id"])
                if thread in self.threads:
                    raise ValueError("duplicate thread start response")
                self._fresh(result["thread"])
                self.threads[thread] = dict(latest=None, pending=None, start_ref=reference)
                self._policy(thread, result, "sandbox", reference, "thread/start response")
            elif request["method"] == "turn/start":
                thread = request["params"]["threadId"]
                turn = _text(result["turn"]["id"])
                self._turn(thread, turn, request["raw_ref"], "response", reference)
            return
        if method == "thread/started":
            thread = _text(params["thread"]["id"])
            self._fresh(params["thread"])
            if thread in self.announced:
                raise ValueError("duplicate thread announcement")
            self.announced[thread] = reference
        elif method == "thread/settings/updated":
            thread = params["threadId"]
            if thread not in self.threads:
                raise ValueError("settings for unknown thread")
            self._policy(thread, params["threadSettings"], "sandboxPolicy", reference, method)
        elif method == "turn/started":
            thread, turn = params["threadId"], _text(params["turn"]["id"])
            pending = self.threads[thread]["pending"]
            request = self.pending.get(pending)
            prompt = request["raw_ref"] if request else self.turns[(thread, turn)]["prompt_ref"]
            self._turn(thread, turn, prompt, "notification", reference)
        elif method == "turn/completed":
            thread, turn = params["threadId"], params["turn"]["id"]
            state = self.turns[(thread, turn)]
            if (state["complete"] or not state["notification_ref"] or not state["response_ref"]
                    or self.threads[thread]["latest"] != turn):
                raise ValueError("unmatched or duplicate turn completion")
            if params["turn"]["status"] not in {"completed", "failed", "interrupted"}:
                raise ValueError("invalid terminal status")
            state["complete"] = reference
        elif method == "thread/tokenUsage/updated":
            thread, turn = params["threadId"], params["turnId"]
            state = self.turns[(thread, turn)]
            if (self.threads[thread]["latest"] != turn or self.threads[thread]["pending"] is not None
                    or not state["notification_ref"] or not state["response_ref"]):
                raise ValueError("usage outside acknowledged latest turn")
            counters = _counters(params["tokenUsage"]["total"])
            prior = [s for s in self.samples if s["thread_id"] == thread]
            if any(counters[k] is not None and s["counters"][k] is not None
                   and counters[k] < s["counters"][k] for s in prior for k in counters):
                raise ValueError("counter reset within fresh epoch")
            if any(v is None for v in counters.values()):
                self.findings.append(dict(code="usage-unavailable", raw_ref=reference,
                                          reason="sample contains unavailable counters"))
            sample = dict(thread_id=thread, turn_id=turn, raw_ref=reference,
                          counters=counters, native=copy.deepcopy(params["tokenUsage"]))
            self.samples.append(sample)
            state["samples"].append(sample)
        elif method in {"thread/compacted", "hook/started", "hook/completed", "model/rerouted"}:
            raise ValueError("unqualified internal work or model transition")
        elif method in {"item/started", "item/completed"}:
            self._active(params)
            if params["item"]["type"] not in {"agentMessage", "userMessage", "reasoning", "plan", "commandExecution"}:
                raise ValueError("unqualified native item or compaction")
        elif method in {"item/agentMessage/delta", "item/reasoning/textDelta",
                        "item/reasoning/summaryTextDelta", "item/reasoning/summaryPartAdded",
                        "item/commandExecution/outputDelta", "turn/plan/updated", "turn/diff/updated"}:
            self._active(params)
        elif method == "thread/status/changed":
            if params["threadId"] not in self.threads:
                raise ValueError("unknown status thread")
        else:
            raise ValueError("unsupported notification: " + str(method))

    @staticmethod
    def _fresh(thread):
        if thread.get("forkedFromId") or thread.get("parentThreadId") or thread.get("turns") != []:
            raise ValueError("fresh thread requires explicit empty history and no inherited lineage")

    def _active(self, params):
        state = self.turns[(params["threadId"], params["turnId"])]
        if state["complete"] or not state["notification_ref"]:
            raise ValueError("item outside active turn")

    def _turn(self, thread, turn, prompt, source, reference):
        state = self.threads[thread]
        key = (thread, turn)
        if key not in self.turns:
            if state["pending"] is None:
                raise ValueError("unrequested turn")
            old = state["latest"]
            self.turns[key] = dict(prompt_ref=prompt, response_ref=None, notification_ref=None,
                complete=None, samples=[], previous_turn=old)
            state["latest"] = turn
        current = self.turns[key]
        if current[source + "_ref"] or current["prompt_ref"] != prompt:
            raise ValueError("duplicate or mismatched turn acknowledgment")
        # A second identity for the same pending prompt must not become work.
        if any(k != key and v["prompt_ref"] == prompt for k, v in self.turns.items()):
            raise ValueError("turn response/notification identity mismatch")
        current[source + "_ref"] = reference
        if current["response_ref"] and current["notification_ref"]:
            state["pending"] = None

    def finish(self):
        self.closed = True
        findings = copy.deepcopy(self.findings)
        if (self.pending or not self.turns or set(self.threads) != set(self.announced)
                or any(not v["complete"] for v in self.turns.values())):
            findings.append(dict(code="incomplete-lifecycle", raw_ref=None,
                                 reason="missing request, thread or turn boundary"))
        windows = []
        for (thread, turn), state in self.turns.items():
            previous = state["previous_turn"]
            before = self.turns[(thread, previous)]["samples"] if previous is not None else []
            baseline = (before[-1]["counters"] if before else
                        {k: (0 if previous is None else None) for k in COUNTERS})
            samples = state["samples"]
            final = samples[-1]["counters"] if samples else {k: None for k in COUNTERS}
            delta = {}
            for k in COUNTERS:
                final_value, baseline_value = final[k], baseline[k]
                delta[k] = (final_value - baseline_value
                            if final_value is not None and baseline_value is not None else None)
            try:
                if any(v is not None and v < 0 for v in delta.values()):
                    raise ValueError("negative counter delta")
                _subsets(delta)
            except ValueError as exc:
                findings.append(dict(code="usage-delta", raw_ref=samples[-1]["raw_ref"] if samples else None,
                                     reason=str(exc)))
            if any(v is None for v in delta.values()):
                findings.append(dict(code="usage-unavailable", raw_ref=None,
                                     reason="missing counter or baseline for " + thread + "/" + turn))
            windows.append(dict(thread_id=thread, turn_id=turn, epoch="fresh:" + thread,
                basis="fresh" if previous is None else "continuation", baseline=copy.deepcopy(baseline),
                baseline_assumption="fresh-thread-zero; native qualification pending" if previous is None else None,
                final=copy.deepcopy(final), delta=delta,
                baseline_ref=before[-1]["raw_ref"] if before else None,
                baseline_provenance=self.threads[thread]["start_ref"] if previous is None else None,
                final_ref=samples[-1]["raw_ref"] if samples else None,
                prompt_ref=state["prompt_ref"], start_ref=state["notification_ref"], end_ref=state["complete"]))
        totals = {k: sum(w["delta"][k] for w in windows) for k in COUNTERS} if not findings else None
        return dict(instrumentation=INSTRUMENTATION, host_version=HOST_VERSION,
            instrumentation_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            binary_sha256=BINARY_SHA256, mode=self.mode, runtime_qualified=False, launch_authorized=False,
            permission_evidence=copy.deepcopy(self.permissions), usage_samples=copy.deepcopy(self.samples),
            counter_windows=windows, reported_counter_totals=totals, findings=findings,
            effective_permissions=None, qualified_usage_totals=None,
            qualification_blockers=["effective filesystem/network enforcement not established",
                "fresh counter semantics require native qualification; resume/fork/compaction unsupported",
                "action, hook and invocation attribution are outside this evidence binding"])


def inspect_attempt(directory, capability):
    """Read a new, explicitly opted-in journal without modifying or regrading it."""
    directory = Path(directory)
    recovered = recover_attempt(directory)
    if recovered["findings"] or recovered["status"] != "complete":
        raise ValueError("capture integrity incomplete: " + "; ".join(recovered["findings"]))
    records = recovered["records"]
    if (sum(r["kind"] == "attempt.finished" for r in records) != 1
            or any(r["kind"] in {"transport.start_failed", "transport.truncated",
                                 "transport.cleanup_error", "transport.cleanup_failed",
                                 "capture.error", "snapshot.error"} for r in records)):
        raise ValueError("capture contains contradictory terminal or error records")
    manifest = json.loads((directory / records[0]["data"]["manifest_ref"]).read_bytes())
    if manifest.get("evidence_binding") != INSTRUMENTATION:
        raise ValueError("capture was not prepared for this binding; historical captures stay frozen")
    if manifest.get("host_version") != HOST_VERSION or manifest.get("binary_sha256") != BINARY_SHA256:
        raise ValueError("capture host identity mismatch")
    expected_digest = hashlib.sha256(json.dumps(capability, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if manifest.get("capability_sha256") != expected_digest:
        raise ValueError("capture capability inventory mismatch")
    observer = CodexEvidence(capability, mode=manifest.get("mode"))
    raw_receive, framed_receive = bytearray(), bytearray()
    sent, intended = [], []
    for record in records:
        kind, data = record["kind"], record["data"]
        if kind == "raw" and data["channel"] == "receive":
            raw_receive.extend((directory / data["blob_ref"]).read_bytes())
        if kind == "transport.sent":
            sent.append(data["blob_ref"])
        if kind == "transport.frame" or (kind == "raw" and data["channel"] == "send"):
            reference = data["blob_ref"]
            payload = (directory / reference).read_bytes()
            direction = "receive" if kind == "transport.frame" else "send"
            if direction == "receive":
                framed_receive.extend(payload)
            else:
                intended.append(reference)
            if not observer.poisoned:
                try:
                    observer.observe(direction, json.loads(payload), reference, record["elapsed_ms"])
                except ValueError as exc:
                    if not observer.poisoned:
                        observer.poisoned = True
                        observer.findings.append(dict(code="invalid-json", raw_ref=reference,
                                                      reason=str(exc)))
                    # Raw capture remains intact; failed report cannot yield totals.
    if raw_receive != framed_receive or intended != sent:
        raise ValueError("raw/framed streams or confirmed sends do not match")
    report = observer.finish()
    report["capability_sha256"] = expected_digest
    report["journal_sha256"] = hashlib.sha256((directory / "journal.jsonl").read_bytes()).hexdigest()
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", required=True, type=Path)
    parser.add_argument("--capability", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = inspect_attempt(args.capture, json.loads(args.capability.read_bytes()))
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(result, indent=2, allow_nan=False) + "\n")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 1 if result["findings"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
