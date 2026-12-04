import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import mailai


class FakeStore:
    def __init__(self, mails):
        self.mails = mails

    def all(self, limit=120, **_):
        return self.mails[:limit]


def mail(i, subject=None):
    return {'id': f'acc#{i}', 'from': f'sender{i}@example.com',
            'subject': subject or f'subject {i}', 'snippet': 'hello',
            'ts': '2026-10-20T10:00:00-07:00', 'links': []}


def answer(n, skip=()):
    items = [{'i': i, 'tags': ['学业'], 'level': 2, 'summary': f's{i}', 'why': 'w',
              'links': [], 'events': []} for i in range(1, n + 1) if i not in skip]
    return {'raw': json.dumps({'items': items}, ensure_ascii=False),
            'structured': {'items': items}, 'env': {'total_cost_usd': 0.001}, 'secs': 0.1}


def batch_size(prompt):
    return prompt.count('   主题 ')


class AnalyzerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.tags = mailai.TagStore(Path(self.dir.name) / 'mail_ai.json')

    def tearDown(self):
        self.dir.cleanup()

    def analyzer(self, mails):
        return mailai.Analyzer(FakeStore(mails), self.tags, Path(self.dir.name))

    def run_once(self, an):
        an._lock.acquire()
        an._run()

    def test_poison_mail_only_strikes_itself(self):
        mails = [mail(i) for i in range(6)] + [mail(6, 'POISON')]
        calls = []

        def fake(prompt, model, **_):
            calls.append(batch_size(prompt))
            if 'POISON' in prompt:
                raise RuntimeError('model wrote broken JSON')
            return answer(batch_size(prompt))

        an = self.analyzer(mails)
        with patch.object(mailai, 'call_claude', side_effect=fake):
            self.run_once(an)
        good = [m['id'] for m in mails[:6]]
        self.assertTrue(all(self.tags.has(mid) for mid in good))
        self.assertFalse(self.tags.has('acc#6'))
        self.assertEqual(an._fails, {'acc#6': 1})
        self.assertEqual(calls[0], 7)
        self.assertEqual(calls[-1], 1)

    def test_systemic_error_stops_the_round_without_strikes(self):
        an = self.analyzer([mail(i) for i in range(30)])
        with patch.object(mailai, 'call_claude',
                          side_effect=mailai.CallError('usage limit reached')) as call:
            self.run_once(an)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(an._fails, {})
        self.assertEqual(self.tags.count(), 0)
        self.assertIn('usage limit', an.state['errors'][0])

    def test_usage_limit_pauses_automatic_runs_until_reset(self):
        an = self.analyzer([mail(i) for i in range(3)])
        said = "You've hit your session limit · resets 5:30pm (America/Los_Angeles)"
        with patch.object(mailai, 'call_claude', side_effect=mailai.CallError(said)):
            self.run_once(an)
        self.assertGreater(an._retry_at, time.time())
        self.assertTrue(an.snapshot()['paused_until'])
        # 收信之后顺手催的那一下:冷却期里不跑,不再一遍遍撞额度
        self.assertFalse(an.analyze_now())
        # 手点的照跑;这一批成了,冷却就解除
        with patch.object(mailai.threading, 'Thread') as thread:
            self.assertTrue(an.analyze_now(manual=True))
        thread.return_value.start.assert_called_once()
        with patch.object(mailai, 'call_claude',
                          side_effect=lambda p, m, **_: answer(batch_size(p))):
            an._run()
        self.assertEqual(an._retry_at, 0.0)
        self.assertEqual(self.tags.count(), 3)

    def test_other_systemic_errors_do_not_pause(self):
        an = self.analyzer([mail(0)])
        with patch.object(mailai, 'call_claude',
                          side_effect=mailai.CallError('network unreachable')):
            self.run_once(an)
        self.assertEqual(an._retry_at, 0.0)       # 断网之类照旧下一轮就再试

    def test_skipped_mails_are_rerun_on_their_own(self):
        sizes = []

        def fake(prompt, model, **_):
            n = batch_size(prompt)
            sizes.append(n)
            return answer(n, skip={2} if n == 3 else ())

        an = self.analyzer([mail(i) for i in range(3)])
        with patch.object(mailai, 'call_claude', side_effect=fake):
            self.run_once(an)
        self.assertEqual(sizes, [3, 1])
        self.assertEqual(self.tags.count(), 3)
        self.assertEqual(an._fails, {})

    def test_failed_verdict_is_retried_after_restart(self):
        self.tags.put_many({'acc#0': {'failed': True, 'level': 1, 'tags': ['未分类']},
                            'acc#1': {'level': 2, 'tags': ['学业']}})
        an = self.analyzer([mail(0), mail(1)])
        self.assertEqual([m['id'] for m in an.pending()], ['acc#0'])
        an._fails['acc#0'] = mailai.GIVE_UP_AFTER
        self.assertEqual(an.pending(), [])


class CallClaudeTests(unittest.TestCase):
    def setUp(self):
        mailai._unsupported.clear()

    def tearDown(self):
        mailai._unsupported.clear()

    def done(self, rc=0, stdout='', stderr=''):
        return subprocess.CompletedProcess([], rc, stdout=stdout, stderr=stderr)

    def test_lean_flags_and_structured_output(self):
        items = [{'i': 1, 'summary': '提到"Bay Area"也符合'}]
        env = {'is_error': False, 'structured_output': {'items': items}, 'result': ''}
        with patch.object(mailai, 'find_claude', return_value='claude'), \
                patch.object(mailai.subprocess, 'run',
                             return_value=self.done(stdout=json.dumps(env))) as run:
            got = mailai.call_claude('prompt', 'haiku', schema=mailai.RESULT_SCHEMA)
        argv = run.call_args[0][0]
        self.assertEqual(argv[argv.index('--tools') + 1], '')
        self.assertIn('--json-schema', argv)
        self.assertIn('--no-session-persistence', argv)
        self.assertEqual(mailai._as_list(got['raw'])[0]['summary'], '提到"Bay Area"也符合')

    def test_old_cli_falls_back_without_unknown_flag(self):
        env = {'is_error': False, 'result': '[{"i":1}]'}
        replies = [self.done(1, stderr="error: unknown option '--json-schema'"),
                   self.done(stdout=json.dumps(env))]
        with patch.object(mailai, 'find_claude', return_value='claude'), \
                patch.object(mailai.subprocess, 'run', side_effect=replies) as run:
            got = mailai.call_claude('prompt', 'haiku', schema=mailai.RESULT_SCHEMA)
        self.assertNotIn('--json-schema', run.call_args_list[1][0][0])
        self.assertIn('--tools', run.call_args_list[1][0][0])
        self.assertEqual(got['raw'], '[{"i":1}]')

    def test_api_errors_are_systemic(self):
        env = {'is_error': True, 'result': 'Claude AI usage limit reached'}
        with patch.object(mailai, 'find_claude', return_value='claude'), \
                patch.object(mailai.subprocess, 'run',
                             return_value=self.done(1, stdout=json.dumps(env))):
            with self.assertRaises(mailai.CallError):
                mailai.call_claude('prompt', 'haiku')

    def test_model_side_errors_are_not_systemic(self):
        env = {'is_error': True, 'result': 'structured output did not validate'}
        with patch.object(mailai, 'find_claude', return_value='claude'), \
                patch.object(mailai.subprocess, 'run',
                             return_value=self.done(1, stdout=json.dumps(env))):
            with self.assertRaises(RuntimeError) as ctx:
                mailai.call_claude('prompt', 'haiku')
        self.assertNotIsInstance(ctx.exception, mailai.CallError)


if __name__ == '__main__':
    unittest.main()
