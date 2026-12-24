"""Execute release guards with synthetic GitHub metadata; never call GitHub."""
import json
import os
from pathlib import Path
import subprocess
import textwrap
import unittest
from unittest.mock import patch

WORKFLOW = Path(__file__).resolve().parents[1] / '.github/workflows/release.yml'
SHA = 'a' * 40
OTHER = 'b' * 40


def step_code(name):
    section = WORKFLOW.read_text().split('      - name: ' + name + '\n', 1)[1]
    lines = section.split('        run: |\n', 1)[1].splitlines()
    block = []
    for line in lines:
        if line.strip() and not line.startswith('          '):
            break
        block.append(line)
    return compile(textwrap.dedent('\n'.join(block)), str(WORKFLOW) + ':' + name, 'exec')


class ReleaseWorkflowGuards(unittest.TestCase):
    def source_guard(self, expected):
        with patch.dict(os.environ, {'GITHUB_SHA': SHA, 'EXPECTED_COMMIT_SHA': expected}), \
             patch('subprocess.run', side_effect=AssertionError('source guard must not call tools')):
            exec(step_code('Verify requested source commit'), {})

    def test_exact_source_and_legacy_empty_input_are_accepted(self):
        self.source_guard(SHA)
        self.source_guard('')

    def test_wrong_or_malformed_source_is_rejected_before_tools(self):
        for value in (OTHER, 'main', 'a' * 39, SHA + '\nmalformed'):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                self.source_guard(value)

    def test_build_depends_on_source_guard_and_release_does_not_block_on_iphone(self):
        source = WORKFLOW.read_text()
        section = source.split('  build:\n', 1)[1]
        self.assertTrue(section.startswith('    needs: source_guard\n'))
        release_section = source.split('  release:\n', 1)[1]
        self.assertTrue(release_section.startswith('    needs: [build]\n'))
        self.assertNotIn('uses: ./.github/workflows/iphone.yml', source)

    def tag_guard(self, *, objects, create_status=0):
        calls = []
        def tool(arguments, **kwargs):
            calls.append(arguments)
            self.assertEqual(arguments[:2], ['gh', 'api'])
            self.assertFalse(any('force' in argument.lower() for argument in arguments))
            if '--method' in arguments:
                self.assertIn('POST', arguments)
                self.assertIn('ref=refs/tags/v2.3.0', arguments)
                self.assertIn('sha=' + SHA, arguments)
                return subprocess.CompletedProcess(arguments, create_status, '{}', '')
            obj = objects.pop(0)
            return subprocess.CompletedProcess(arguments, 0, json.dumps({'object': obj}), '')
        with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'owner/project', 'RELEASE_TAG': 'v2.3.0', 'GITHUB_SHA': SHA}), \
             patch('subprocess.run', side_effect=tool):
            exec(step_code('Create or verify release tag source'), {})
        return calls

    def test_new_tag_is_create_only_and_verified_before_release(self):
        calls = self.tag_guard(objects=[{'type': 'commit', 'sha': SHA}])
        self.assertEqual(len(calls), 2)
        self.assertIn('repos/owner/project/git/ref/tags/v2.3.0', calls[1])

    def test_concurrent_existing_wrong_tag_is_rejected(self):
        with self.assertRaisesRegex(SystemExit, 'another source'):
            self.tag_guard(objects=[{'type': 'commit', 'sha': OTHER}], create_status=422)

    def test_existing_annotated_tag_must_peel_to_the_reviewed_commit(self):
        calls = self.tag_guard(objects=[{'type': 'tag', 'sha': OTHER}, {'type': 'commit', 'sha': SHA}], create_status=422)
        self.assertEqual(len(calls), 3)
        self.assertIn('repos/owner/project/git/tags/' + OTHER, calls[2])
        with self.assertRaisesRegex(SystemExit, 'another source'):
            self.tag_guard(objects=[{'type': 'tag', 'sha': OTHER}, {'type': 'commit', 'sha': OTHER}], create_status=422)

    def test_tag_reference_cycle_is_bounded_and_refused(self):
        with self.assertRaisesRegex(SystemExit, 'another source'):
            self.tag_guard(objects=[{'type': 'tag', 'sha': OTHER}] * 9, create_status=422)


if __name__ == '__main__':
    unittest.main()
