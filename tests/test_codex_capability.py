from __future__ import annotations

from contextlib import redirect_stdout, redirect_stderr
import copy
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from harnessmith.codex_capability import capture, compare, digest, main, pointer, read_schemas, write_new


class CapabilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.binary = self.root / 'codex'
        self.binary.write_bytes(b'fake executable; never executed')
        self.schema = dict(properties={'input': {'$ref': '#/definitions/Input'}},
            definitions={'Input': {'type': 'object', 'properties': {
                'next': {'$ref': '#/definitions/Input'},
                'payload': {'$ref': '#/definitions/Payload'}}},
                'Payload': {'type': 'string'}})
        self.template = dict(inventory_version=1, surface='codex-app-server-stdio',
            launch_authorized=False, binary_sha256=digest(self.binary), cli_version='0.1.0',
            selected_methods=['turn/start'], unresolved=['Runtime unqualified'],
            schema_evidence=[dict(schema_file='Input.json', sha256='0' * 64,
                excerpts={'/properties': self.schema['properties']})])

    def schemas(self, schema=None, template=None):
        (self.root / 'Input.json').write_text(json.dumps(schema or self.schema))
        return read_schemas(self.root, template or self.template)

    def fake_run(self, command, **options):
        self.assertFalse(options['check'])
        self.assertEqual(30, options['timeout'])
        if command[1:] == ['--version']:
            return subprocess.CompletedProcess(command, 0, 'codex-cli 0.2.0\n', 'version warning\n')
        self.assertEqual(['app-server', 'generate-json-schema', '--experimental', '--out'], command[1:-1])
        (Path(command[-1]) / 'Input.json').write_text(json.dumps(self.schema))
        return subprocess.CompletedProcess(command, 0, '', 'schema warning\n')

    def test_capture_executes_only_offline_commands_and_retains_warnings(self):
        with patch('harnessmith.codex_capability.subprocess.run', side_effect=self.fake_run) as run:
            record = capture(self.binary, self.template, '2026-12-02')
        self.assertEqual(2, run.call_count)
        self.assertEqual('0.2.0', record['cli_version'])
        self.assertEqual(digest(self.binary), record['binary_sha256'])
        self.assertFalse(record['runtime_qualified'])
        self.assertFalse(record['launch_authorized'])
        self.assertEqual('schema warning\n', record['commands'][1]['stderr'])
        self.assertEqual(['/definitions/Input', '/definitions/Payload'],
                         list(record['schema_evidence'][0]['referenced_definitions']))

    def test_referenced_definition_drift_is_visible_even_when_excerpt_is_equal(self):
        before = dict(self.template, inventory_version=2, schema_evidence=self.schemas())
        self.schema['definitions']['Payload']['type'] = 'integer'
        after = dict(before, schema_evidence=self.schemas())
        result = compare(before, after)
        self.assertFalse(result['exact_match'])
        row = result['schemas'][0]
        self.assertEqual([], row['excerpt_changes'])
        self.assertTrue(row['reference_scope_comparable'])
        self.assertEqual('integer', row['reference_changes'][0]['after'])

    def test_raw_drift_without_excerpt_changes_is_not_cleared(self):
        before = dict(self.template, schema_evidence=self.schemas())
        after = copy.deepcopy(before)
        after['schema_evidence'][0]['sha256'] = 'f' * 64
        self.assertFalse(compare(before, after)['exact_match'])

    def test_old_record_cannot_claim_referenced_definition_comparison(self):
        current = dict(self.template, inventory_version=2, schema_evidence=self.schemas())
        result = compare(self.template, current)
        self.assertFalse(result['schemas'][0]['reference_scope_comparable'])
        self.assertIsNone(result['schemas'][0]['reference_changes'])
        self.assertFalse(result['exact_match'])

    def test_identity_or_selection_scope_drift_fails_comparison(self):
        current = dict(self.template, inventory_version=2, schema_evidence=self.schemas())
        self.assertTrue(compare(current, current)['exact_match'])
        for field, value in [('binary_sha256', 'a' * 64), ('cli_version', '0.3.0'),
                             ('selected_methods', ['turn/start', 'thread/start'])]:
            with self.subTest(field=field):
                self.assertFalse(compare(current, dict(current, **{field: value}))['exact_match'])
        different = copy.deepcopy(current)
        different['schema_evidence'][0]['excerpts']['/required'] = ['input']
        self.assertFalse(compare(current, different)['selection_scope_equal'])
        a, b = copy.deepcopy(current), copy.deepcopy(current)
        a['schema_evidence'][0]['excerpts']['/properties']['default'] = False
        b['schema_evidence'][0]['excerpts']['/properties']['default'] = 0
        self.assertTrue(compare(a, b)['schemas'][0]['excerpt_changes'])

    def test_method_union_keeps_only_selected_methods(self):
        rows = [{'properties': {'method': {'enum': [name]}}} for name in ['turn/start', 'unrelated']]
        template = copy.deepcopy(self.template)
        template['schema_evidence'][0]['excerpts'] = {'/oneOf': {'selection': 'filtered', 'value': []}}
        got = self.schemas({'oneOf': rows}, template)[0]['excerpts']['/oneOf']
        self.assertEqual([rows[0]], got['value'])
        self.assertEqual('filtered', got['selection'])

    def test_missing_or_external_references_fail_instead_of_dropping_evidence(self):
        for ref in ['#/definitions/Missing', 'https://example.invalid/schema', '#']:
            with self.subTest(ref=ref):
                self.schema['properties']['input']['$ref'] = ref
                with self.assertRaises(ValueError):
                    self.schemas()
        with self.assertRaises(ValueError):
            pointer({}, '/missing')
        self.assertEqual(3, pointer({'a/b': {'~x': 3}}, '/a~1b/~0x'))
        with self.assertRaises(ValueError):
            pointer({}, '/~2')
        for path in ['/a/-1', '/a/01']:
            with self.assertRaises(ValueError):
                pointer({'a': [1, 2]}, path)

    def test_unsafe_duplicate_and_empty_selections_fail_closed(self):
        for name in ['../outside.json', '/absolute.json', 'a/../../outside.json', 'a\\x.json']:
            bad = copy.deepcopy(self.template)
            bad['schema_evidence'][0]['schema_file'] = name
            with self.assertRaises(ValueError):
                read_schemas(self.root, bad)
        for bad in [dict(self.template, schema_evidence=[]),
                    dict(self.template, selected_methods=[]),
                    dict(self.template, schema_evidence=self.template['schema_evidence'] * 2),
                    dict(self.template, launch_authorized=True),
                    dict(self.template, inventory_version=True)]:
            with self.assertRaises(ValueError):
                read_schemas(self.root, bad)

    def test_symlinked_schema_is_rejected(self):
        other = self.root / 'other.json'
        other.write_text('{}')
        (self.root / 'Input.json').symlink_to(other)
        with self.assertRaises(ValueError):
            read_schemas(self.root, self.template)

    def test_binary_change_failure_timeout_and_bad_version_do_not_create_record(self):
        def changing(command, **options):
            result = self.fake_run(command, **options)
            self.binary.write_bytes(b'changed')
            return result
        with patch('harnessmith.codex_capability.subprocess.run', side_effect=changing):
            with self.assertRaisesRegex(ValueError, 'changed during capture'):
                capture(self.binary, self.template, '2026-12-02')
        for result in [subprocess.CompletedProcess([], 1, '', 'failed'),
                       subprocess.CompletedProcess([], 0, 'unexpected version', '')]:
            with patch('harnessmith.codex_capability.subprocess.run', return_value=result):
                with self.assertRaises(ValueError):
                    capture(self.binary, self.template, '2026-12-02')
        with patch('harnessmith.codex_capability.subprocess.run', side_effect=subprocess.TimeoutExpired('codex', 30)):
            with self.assertRaises(subprocess.TimeoutExpired):
                capture(self.binary, self.template, '2026-12-02')

    def test_cli_check_returns_nonzero_on_drift_and_never_overwrites(self):
        record = self.root / 'record.json'
        write_new(record, self.template)
        original = record.read_bytes()
        with self.assertRaises(FileExistsError):
            write_new(record, {})
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with patch('harnessmith.codex_capability.subprocess.run', side_effect=self.fake_run) as run:
                self.assertEqual(2, main(['capture', '--record', str(record), '--binary', str(self.binary),
                    '--date', '2026-12-02', '--output', str(record)]))
                run.assert_not_called()
                self.assertEqual(1, main(['check', '--record', str(record), '--binary', str(self.binary),
                    '--date', '2026-12-02']))
                current = self.root / 'current.json'
                self.assertEqual(0, main(['capture', '--record', str(record), '--binary', str(self.binary),
                    '--date', '2026-12-02', '--output', str(current)]))
                self.assertEqual(0, main(['check', '--record', str(current), '--binary', str(self.binary),
                    '--date', '2026-12-02']))
                self.assertEqual(0, main(['compare', str(current), str(current)]))
        self.assertEqual(original, record.read_bytes())


if __name__ == '__main__':
    unittest.main()
