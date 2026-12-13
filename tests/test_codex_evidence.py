from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from harnessmith.codex_evidence import (
    BINARY_SHA256, HOST_VERSION, INSTRUMENTATION, CodexEvidence, inspect_attempt, main,
)
from harnessmith.native_capture import AttemptJournal
from harnessmith.native_transport import StdioCapture

ROOT = Path(__file__).resolve().parents[1]
CAPABILITY = ROOT / 'evaluations/opt-004/capabilities/codex-0.167.0-alpha.4.1.json'


def settings():
    return dict(approvalPolicy='never', approvalsReviewer='user', cwd='/workspace',
                sandbox=dict(type='readOnly', networkAccess=False),
                activePermissionProfile={'id': ':read-only'}, runtimeWorkspaceRoots=[])


def usage(input_tokens=10, output_tokens=3, **changes):
    total = dict(inputTokens=input_tokens, cachedInputTokens=2, cacheWriteInputTokens=0,
                 outputTokens=output_tokens, reasoningOutputTokens=1,
                 totalTokens=input_tokens + output_tokens if input_tokens is not None else None)
    total.update(changes)
    return dict(total=total, last={'inputTokens': 999999})


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.capability = json.loads(CAPABILITY.read_text())
        self.capability_sha256 = hashlib.sha256(json.dumps(self.capability, sort_keys=True,
                                                          separators=(',', ':')).encode()).hexdigest()
        self.observer = CodexEvidence(self.capability, mode='mock')
        self.frames = []

    def emit(self, method=None, params=None, direction='receive', **kwargs):
        message = dict(kwargs)
        if method is not None:
            message.update(method=method, params=params or {})
        self.frames.append((direction, message))
        self.observer.observe(direction, message, 'raw-' + str(len(self.frames)), len(self.frames))

    def thread(self, thread='thread', rpc=1, **policy):
        self.emit('thread/start', dict(sandbox='danger-full-access'), 'send', id=rpc)
        self.emit('thread/started', {'thread': {'id': thread, 'turns': []}})
        result = dict(settings(), thread={'id': thread, 'turns': []})
        result.update(policy)
        self.emit(id=rpc, result=result)

    def turn(self, turn='a', rpc=2, thread='thread', response_first=False):
        self.emit('turn/start', dict(threadId=thread, input=[{'type': 'text', 'text': 'synthetic'}]), 'send', id=rpc)
        if response_first:
            self.emit(id=rpc, result={'turn': {'id': turn}})
        self.emit('turn/started', dict(threadId=thread, turn={'id': turn}))
        if not response_first:
            self.emit(id=rpc, result={'turn': {'id': turn}})

    def sample(self, turn='a', thread='thread', **kw):
        self.emit('thread/tokenUsage/updated', dict(threadId=thread, turnId=turn, tokenUsage=usage(**kw)))

    def end(self, turn='a', thread='thread'):
        self.emit('turn/completed', dict(threadId=thread, turn={'id': turn, 'status': 'completed'}))

    def complete(self):
        self.thread()
        self.turn()
        self.sample()
        self.end()

    def test_native_response_not_requested_policy_and_no_effective_claim(self):
        self.complete()
        result = self.observer.finish()
        policy = result['permission_evidence'][0]
        self.assertEqual('readOnly', policy['reported']['legacy_sandbox']['type'])
        self.assertEqual('raw-3', policy['raw_ref'])
        self.assertIsNone(result['effective_permissions'])
        self.assertIsNone(result['qualified_usage_totals'])
        self.assertFalse(result['runtime_qualified'])
        self.assertFalse(result['launch_authorized'])
        self.assertEqual([], result['findings'])

    def test_missing_settings_and_forged_profile_do_not_create_permissions(self):
        for change in ({'approvalPolicy': None}, {'approvalsReviewer': 'new-reviewer'},
                       {'sandbox': {'type': 'readOnly', 'networkAccess': 1}},
                       {'sandbox': {'type': 'readOnly', 'extra': 'grant'}},
                       {'runtimeWorkspaceRoots': ['relative']}):
            with self.subTest(change=change):
                self.setUp()
                with self.assertRaises(ValueError):
                    self.thread(**change)
                self.assertIsNone(self.observer.finish()['reported_counter_totals'])

    def test_missing_native_defaults_remain_missing(self):
        self.thread(sandbox={'type': 'readOnly'}, activePermissionProfile=None)
        self.turn()
        self.sample()
        self.end()
        policy = self.observer.finish()['permission_evidence'][0]['reported']
        self.assertEqual({'type': 'readOnly'}, policy['legacy_sandbox'])
        self.assertIsNone(policy['active_profile'])

    def test_granular_approval_flags_preserved(self):
        flags = dict(mcp_elicitations=False, rules=False, sandbox_approval=False)
        self.thread(approvalPolicy={'granular': flags})
        self.assertEqual({'granular': flags}, self.observer.permissions[0]['reported']['approval_policy'])

    def test_settings_changes_retain_before_after_and_block_totals(self):
        for change in ({'approvalsReviewer': 'auto_review'}, {'approvalPolicy': 'on-request'},
                       {'sandboxPolicy': {'type': 'workspaceWrite', 'writableRoots': ['/workspace']}},
                       {'activePermissionProfile': {'id': 'custom'}}, {'cwd': '/other'}):
            with self.subTest(change=change):
                self.setUp()
                self.complete()
                value = settings()
                value['sandboxPolicy'] = value.pop('sandbox')
                value.update(change)
                self.emit('thread/settings/updated', dict(threadId='thread', threadSettings=value))
                result = self.observer.finish()
                self.assertEqual(2, len(result['permission_evidence']))
                self.assertIn('permission-change', [x['code'] for x in result['findings']])
                self.assertIsNone(result['reported_counter_totals'])

    def test_identical_policy_update_does_not_claim_transition(self):
        self.complete()
        value = settings()
        value['sandboxPolicy'] = value.pop('sandbox')
        self.emit('thread/settings/updated', dict(threadId='thread', threadSettings=value))
        self.assertFalse(self.observer.finish()['permission_evidence'][-1]['changed'])

    def test_multiple_turn_deltas_duplicate_updates_and_last_never_added(self):
        self.complete()
        self.sample()  # Identical terminal sample is retained, not added.
        self.turn('b', 3, response_first=True)
        self.sample('b', input_tokens=25, output_tokens=7)
        self.sample('b', input_tokens=25, output_tokens=7)
        self.end('b')
        report = self.observer.finish()
        self.assertEqual(4, len(report['usage_samples']))
        self.assertEqual([10, 15], [w['delta']['input_tokens'] for w in report['counter_windows']])
        self.assertEqual(25, report['reported_counter_totals']['input_tokens'])
        self.assertEqual('raw-9', report['counter_windows'][1]['baseline_ref'])
        self.assertEqual(999999, report['usage_samples'][0]['native']['last']['inputTokens'])

    def test_two_threads_have_separate_baselines_and_provenance(self):
        self.complete()
        self.thread('other', 10)
        start_ref = 'raw-' + str(len(self.frames))
        self.turn('a', 11, 'other')
        self.sample(thread='other', input_tokens=12)
        self.end(thread='other')
        report = self.observer.finish()
        self.assertEqual(22, report['reported_counter_totals']['input_tokens'])
        self.assertEqual(start_ref, report['counter_windows'][1]['baseline_provenance'])

    def test_missing_cache_write_is_not_zero_and_later_total_cannot_repair_gap(self):
        self.thread()
        self.turn()
        self.sample(cacheWriteInputTokens=None)
        self.end()
        self.turn('b', 3)
        self.sample('b', input_tokens=20)
        self.end('b')
        report = self.observer.finish()
        self.assertIsNone(report['counter_windows'][1]['delta']['cache_write_input_tokens'])
        self.assertIsNone(report['reported_counter_totals'])

    def test_missing_turn_sample_does_not_use_zero_for_continuation(self):
        self.thread()
        self.turn()
        self.end()
        self.turn('b', 3)
        self.sample('b', input_tokens=20)
        self.end('b')
        result = self.observer.finish()
        self.assertIsNone(result['counter_windows'][1]['baseline']['input_tokens'])
        self.assertIsNone(result['reported_counter_totals'])

    def test_negative_boolean_and_invalid_subset_counters_poison_report(self):
        for fields in ({'input_tokens': -1}, {'input_tokens': True},
                       {'cachedInputTokens': 20}, {'reasoningOutputTokens': 99}):
            with self.subTest(fields=fields):
                self.setUp()
                self.thread()
                self.turn()
                with self.assertRaises(ValueError):
                    self.sample(**fields)
                self.assertIsNone(self.observer.finish()['reported_counter_totals'])

    def test_reset_cannot_hide_behind_missing_intermediate_value(self):
        self.thread()
        self.turn()
        self.sample(input_tokens=20)
        self.sample(input_tokens=None)
        with self.assertRaisesRegex(ValueError, 'reset'):
            self.sample(input_tokens=10)

    def test_delta_subsets_checked_independently_of_cumulative_subsets(self):
        self.complete()
        self.turn('b', 3)
        self.sample('b', input_tokens=11, cachedInputTokens=4)
        self.end('b')
        result = self.observer.finish()
        self.assertIn('usage-delta', [x['code'] for x in result['findings']])
        self.assertIsNone(result['reported_counter_totals'])

    def test_stale_usage_after_next_prompt_rejected_even_before_turn_ack(self):
        self.complete()
        self.emit('turn/start', dict(threadId='thread', input=[{'type': 'text', 'text': 'next'}]), 'send', id=3)
        with self.assertRaises(ValueError):
            self.sample()

    def test_unknown_thread_turn_and_duplicate_completions_fail(self):
        for action in (lambda s: s.sample(thread='unknown'), lambda s: s.sample(turn='unknown'),
                       lambda s: s.end()):
            self.setUp()
            self.complete()
            with self.assertRaises(ValueError):
                action(self)

    def test_mismatched_response_identity_is_not_an_extra_turn(self):
        self.thread()
        self.emit('turn/start', dict(threadId='thread', input=[{'type': 'text', 'text': 'task'}]), 'send', id=2)
        self.emit('turn/started', dict(threadId='thread', turn={'id': 'a'}))
        with self.assertRaisesRegex(ValueError, 'identity mismatch'):
            self.emit(id=2, result={'turn': {'id': 'wrong'}})

    def test_overlapping_and_unrequested_work_rejected(self):
        self.thread()
        self.turn()
        with self.assertRaisesRegex(ValueError, 'overlapping'):
            self.turn('b', 3)

    def test_inherited_history_lifecycle_controls_and_internal_work_rejected(self):
        for method in ('thread/resume', 'thread/fork', 'thread/compact/start', 'turn/interrupt'):
            self.setUp()
            with self.assertRaisesRegex(ValueError, 'unqualified'):
                self.emit(method, {}, 'send', id=1)
        self.setUp()
        with self.assertRaisesRegex(ValueError, 'fresh thread'):
            self.emit('thread/started', {'thread': {'id': 'child', 'turns': [], 'forkedFromId': 'parent'}})
        self.setUp()
        self.thread()
        self.turn()
        with self.assertRaises(ValueError):
            self.emit('item/started', dict(threadId='thread', turnId='a', item={'type': 'contextCompaction'}))

    def test_turn_policy_override_rejected(self):
        self.thread()
        with self.assertRaisesRegex(ValueError, 'override'):
            self.emit('turn/start', dict(threadId='thread', input=[{'type': 'text'}],
                                        approvalPolicy='never'), 'send', id=2)

    def test_unsupported_schema_and_host_identity_fail_before_observation(self):
        for key, value in (('cli_version', 'other'), ('binary_sha256', '0' * 64)):
            capability = copy.deepcopy(self.capability)
            capability[key] = value
            with self.assertRaisesRegex(ValueError, 'identity'):
                CodexEvidence(capability, mode='mock')
        capability = copy.deepcopy(self.capability)
        capability['schema_evidence'][3]['sha256'] = '0' * 64
        with self.assertRaises(ValueError):
            CodexEvidence(capability, mode='mock')

    def test_incomplete_finish_and_failed_observer_cannot_be_reused(self):
        self.thread()
        self.turn()
        self.sample()
        self.assertIsNone(self.observer.finish()['reported_counter_totals'])
        with self.assertRaisesRegex(ValueError, 'finalized'):
            self.end()

    def journal(self, path, *, frames=None, manifest=None, finish=True):
        manifest = manifest or dict(evidence_binding=INSTRUMENTATION, mode='mock',
                                    host_version=HOST_VERSION, binary_sha256=BINARY_SHA256,
                                    capability_sha256=self.capability_sha256)
        journal = AttemptJournal(path, manifest)
        for direction, message in frames or self.frames:
            payload = (json.dumps(message) + '\n').encode()
            ref, _ = journal.raw(direction, payload)
            journal.append('transport.sent' if direction == 'send' else 'transport.frame', {'blob_ref': ref})
        if finish:
            journal.append('attempt.finished', {'status': 'complete'})
        return journal

    def test_journal_inspection_keeps_raw_and_cli_output_exclusive(self):
        self.complete()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'attempt'
            self.journal(path)
            original = (path / 'journal.jsonl').read_bytes()
            with patch('subprocess.Popen', side_effect=AssertionError('must not launch')):
                report = inspect_attempt(path, self.capability)
                output = Path(temp) / 'report.json'
                argv = ['--capture', str(path), '--capability', str(CAPABILITY), '--output', str(output)]
                self.assertEqual(0, main(argv))
                self.assertEqual(2, main(argv))
            self.assertEqual(10, report['reported_counter_totals']['input_tokens'])
            self.assertEqual(hashlib.sha256(original).hexdigest(), report['journal_sha256'])
            self.assertEqual(original, (path / 'journal.jsonl').read_bytes())

    def test_historical_corrupt_and_unconfirmed_captures_rejected(self):
        self.complete()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            self.journal(path / 'historical', manifest={'mode': 'mock'})
            with self.assertRaisesRegex(ValueError, 'historical'):
                inspect_attempt(path / 'historical', self.capability)
            self.journal(path / 'unsent', frames=[('send', {'id': 1, 'method': 'thread/start'})])
            p = path / 'unsent/journal.jsonl'
            rows = [json.loads(line) for line in p.read_text().splitlines()]
            rows = [r for r in rows if r['kind'] != 'transport.sent']
            for i, r in enumerate(rows):
                r['sequence'] = i
            p.write_text(''.join(json.dumps(r) + '\n' for r in rows))
            with self.assertRaisesRegex(ValueError, 'confirmed sends'):
                inspect_attempt(path / 'unsent', self.capability)
            blob = next((path / 'unsent/blobs').iterdir())
            blob.write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError, 'integrity'):
                inspect_attempt(path / 'unsent', self.capability)

    def test_fake_stdio_capture_retains_every_frame_and_is_read_only(self):
        self.complete()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            script = path / 'fake.py'
            # Exchange fixed synthetic protocol responses; no host or model is started.
            script.write_text('import json,sys,time\n' + '\n'.join(
                'sys.stdin.readline()' if direction == 'send' else 'print(' + repr(json.dumps(message)) + ',flush=True)'
                for direction, message in self.frames) + '\ntime.sleep(30)\n')
            journal = AttemptJournal(path / 'capture', dict(evidence_binding=INSTRUMENTATION,
                mode='mock', host_version=HOST_VERSION, binary_sha256=BINARY_SHA256,
                capability_sha256=self.capability_sha256))
            with StdioCapture(journal, [sys.executable, '-u', str(script)], cwd=path, env={}, timeout=5) as client:
                for direction, message in self.frames:
                    if direction == 'send':
                        client.send(message)
                    else:
                        self.assertEqual(message, client.receive().message())
            journal.append('attempt.finished', {'status': 'complete'})
            report = inspect_attempt(path / 'capture', self.capability)
            self.assertEqual([], report['findings'])
            self.assertEqual(10, report['reported_counter_totals']['input_tokens'])

    def test_malformed_json_after_valid_turn_cannot_produce_totals(self):
        self.complete()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'attempt'
            journal = self.journal(path, finish=False)
            ref, _ = journal.raw('receive', b'{bad json}\n')
            journal.append('transport.frame', {'blob_ref': ref})
            journal.append('attempt.finished', {'status': 'complete'})
            report = inspect_attempt(path, self.capability)
            self.assertIn('invalid-json', [f['code'] for f in report['findings']])
            self.assertIsNone(report['reported_counter_totals'])

    def test_receive_frame_not_in_raw_stream_rejected(self):
        self.complete()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'attempt'
            journal = self.journal(path, finish=False)
            ref = journal.blob(b'{}\n')
            journal.append('transport.frame', {'blob_ref': ref})
            journal.append('attempt.finished', {'status': 'complete'})
            with self.assertRaisesRegex(ValueError, 'raw/framed'):
                inspect_attempt(path, self.capability)

    def test_wrong_inventory_cannot_inspect_a_capture(self):
        self.complete()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'attempt'
            self.journal(path)
            other = copy.deepcopy(self.capability)
            other['observed_on'] = '2026-12-08'
            with self.assertRaisesRegex(ValueError, 'inventory mismatch'):
                inspect_attempt(path, other)

    def test_terminal_errors_and_multiple_completions_cannot_be_repaired(self):
        self.complete()
        with tempfile.TemporaryDirectory() as temp:
            for kind in ('capture.error', 'transport.truncated', 'transport.cleanup_error',
                         'transport.cleanup_failed', 'attempt.finished'):
                path = Path(temp) / kind
                journal = self.journal(path, finish=False)
                journal.append(kind, {'status': 'incomplete'})
                journal.append('attempt.finished', {'status': 'complete'})
                with self.assertRaisesRegex(ValueError, 'contradictory'):
                    inspect_attempt(path, self.capability)

    def test_unqualified_native_mode_does_not_turn_samples_into_qualified_totals(self):
        self.observer = CodexEvidence(self.capability, mode='native')
        self.complete()
        result = self.observer.finish()
        self.assertEqual('native', result['mode'])
        self.assertIsNone(result['qualified_usage_totals'])
        self.assertFalse(result['runtime_qualified'])

    def test_missing_counter_key_and_late_action_are_not_silently_accepted(self):
        self.thread()
        self.turn()
        value = usage()
        del value['total']['cacheWriteInputTokens']
        self.emit('thread/tokenUsage/updated', dict(threadId='thread', turnId='a', tokenUsage=value))
        self.end()
        with self.assertRaisesRegex(ValueError, 'outside active'):
            self.emit('item/completed', dict(threadId='thread', turnId='a', item={'type': 'commandExecution'}))
        result = self.observer.finish()
        self.assertIsNone(result['counter_windows'][0]['final']['cache_write_input_tokens'])
        self.assertIsNone(result['reported_counter_totals'])


if __name__ == '__main__':
    unittest.main()
