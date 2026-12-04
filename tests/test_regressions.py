import ast
from datetime import datetime
import importlib
import io
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import briefings
import chat_bridge
import mailbox
import platform_id
from briefings import BriefingRunner

ROOT = Path(__file__).resolve().parents[1]


class ChatRegressionTests(unittest.TestCase):
    def test_long_unicode_prompt_and_large_stderr(self):
        session = chat_bridge.ChatSession(ROOT)
        original = subprocess.Popen
        prompt = '课程邮件上下文' * 20000
        script = ("import sys,json; sys.stderr.write('x'*200000); sys.stderr.flush(); "
                  "s=sys.stdin.buffer.read().decode('utf-8'); "
                  "print(json.dumps({'type':'stream_event','event':{'type':"
                  "'content_block_delta','delta':{'type':'text_delta','text':str(len(s))}}})); "
                  "print(json.dumps({'type':'result','subtype':'success','session_id':'new'}))")

        def launch(argv, **kwargs):
            self.assertNotIn(prompt, argv)
            return original([sys.executable, '-c', script], **kwargs)

        with patch.object(chat_bridge, 'find_claude', return_value='claude'), \
                patch.object(chat_bridge.subprocess, 'Popen', side_effect=launch):
            self.assertTrue(session._stream(prompt))
        self.assertEqual(session.last_text, str(len(prompt)))
        self.assertIsNone(session._proc)

    def test_partial_failure_is_reported_without_retry(self):
        session = chat_bridge.ChatSession(ROOT)
        session.session_id = 'old'

        def stream(_):
            session.last_text = 'unfinished answer'
            session._last_error = 'connection lost'
            return False

        with patch.object(session, '_stream', side_effect=stream) as run:
            session._run('question')
        self.assertEqual(run.call_count, 1)
        self.assertFalse(session.succeeded)
        self.assertTrue(any(e['kind'] == 'error' for e in session.drain()))

    def test_nonzero_exit_after_text_is_failure(self):
        session = chat_bridge.ChatSession(ROOT)
        proc = MagicMock()
        proc.stdout = io.StringIO(json.dumps({'type': 'stream_event', 'event': {
            'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': 'partial'}}}) + '\n')
        proc.returncode = 1
        proc.poll.return_value = 1
        with patch.object(chat_bridge, 'find_claude', return_value='claude'), \
                patch.object(chat_bridge.subprocess, 'Popen', return_value=proc):
            self.assertFalse(session._stream('question'))

    def test_cancelled_resume_does_not_restart(self):
        session = chat_bridge.ChatSession(ROOT)
        session.session_id = 'old'

        def stream(_):
            session.cancel()
            return False

        with patch.object(session, '_stream', side_effect=stream) as run:
            session._run('question')
        self.assertEqual(run.call_count, 1)
        self.assertFalse(session.succeeded)
        self.assertFalse(any(e['kind'] == 'error' for e in session.drain()))

    def test_session_id_refreshes(self):
        session = chat_bridge.ChatSession(ROOT)
        session.session_id = 'old'
        session._handle({'type': 'result', 'subtype': 'success', 'session_id': 'new'})
        self.assertEqual(session.session_id, 'new')

    def test_result_error_after_partial_text_is_reported(self):
        session = chat_bridge.ChatSession(ROOT)

        def stream(_):
            session.last_text = 'partial'
            session._handle({'type': 'result', 'subtype': 'error_max_turns'})
            return True

        with patch.object(session, '_stream', side_effect=stream):
            session._run('question')
        self.assertFalse(session.succeeded)
        self.assertTrue(any(e['kind'] == 'error' for e in session.drain()))

    def test_successful_briefing_still_archived(self):
        runner = object.__new__(BriefingRunner)
        runner.pending_date = '2026-09-23'
        runner.store = MagicMock()
        session = chat_bridge.ChatSession(ROOT)
        text = 'PA5 还剩 15 小时,状态仍是 unsubmitted;除此之外 Canvas 上连着第二天一个数字没动。'
        session.last_text = text
        session.succeeded = True
        runner.on_session_done(session)
        runner.store.put.assert_called_once_with('2026-09-23', text, 0.0)

    def test_preamble_only_briefing_is_retried_then_kept(self):
        # 2026-11-28:模型只说了一句开场白就收工,被当成当天的简报存了下来
        runner = object.__new__(BriefingRunner)
        runner.store = MagicMock()
        session = chat_bridge.ChatSession(ROOT)
        session.last_text = "I'll run the briefing."
        session.succeeded = True
        for _ in range(briefings.SHORT_RETRIES):
            runner.pending_date = '2026-11-28'
            runner.on_session_done(session)
            runner.store.put.assert_not_called()
        runner.pending_date = '2026-11-28'
        runner.on_session_done(session)      # 再短也不能无限重跑
        runner.store.put.assert_called_once()

    def test_usage_limit_briefing_waits_for_reset(self):
        store = MagicMock()
        store.has.return_value = False
        session = MagicMock()
        session.is_busy.return_value = False
        runner = BriefingRunner(store, session, lambda: None,
                                hour_provider=lambda: 0,
                                prompt_builder=lambda s, d: 'daily-briefing')
        runner.pending_date = '2026-11-30'
        failed = chat_bridge.ChatSession(ROOT)
        failed.last_error = "本次回答异常结束:You've hit your session limit · resets 5:30pm (America/Los_Angeles)"
        runner.on_session_done(failed)
        store.put.assert_not_called()
        self.assertGreater(runner._not_before, time.time())
        got = runner.trigger()
        self.assertFalse(got['started'])
        session.send_async.assert_not_called()
        self.assertTrue(runner.trigger(force=True)['started'])    # 手点的照跑
        runner._not_before = time.time() - 1
        session.send_async.reset_mock()
        self.assertTrue(runner.trigger()['started'])

    def test_is_error_result_is_failure_and_keeps_reason(self):
        session = chat_bridge.ChatSession(ROOT)
        said = "You've hit your session limit · resets 5:30pm (America/Los_Angeles)"

        def stream(_):
            session._handle({'type': 'result', 'subtype': 'success', 'is_error': True,
                             'result': said})
            return True

        with patch.object(session, '_stream', side_effect=stream):
            session._run('daily-briefing')
        self.assertFalse(session.succeeded)
        self.assertIn('resets 5:30pm', session.last_error)

    def test_usage_reset_time_parsing(self):
        now = datetime(2026, 11, 30, 14, 0)
        at = chat_bridge.usage_reset_at
        self.assertEqual(at("You've hit your session limit · resets 5:30pm (America/Los_Angeles)", now),
                         datetime(2026, 11, 30, 17, 30))
        self.assertEqual(at("You've hit your session limit · resets 2am (America/Los_Angeles)", now),
                         datetime(2026, 12, 1, 2, 0))
        self.assertEqual(at("limit · resets 12am", now), datetime(2026, 12, 1, 0, 0))
        self.assertEqual(at("weekly limit · resets Dec 3, 5pm (America/Los_Angeles)", now),
                         datetime(2026, 12, 3, 17, 0))
        self.assertEqual(at("limit · resets Jan 2 at 9am", datetime(2026, 12, 30, 8, 0)),
                         datetime(2027, 1, 2, 9, 0))
        self.assertIsNone(at("claude 报错:model wrote broken JSON", now))
        self.assertIsNone(at("", now))

    def test_callback_finishes_before_done_and_unlock(self):
        def done(session):
            self.assertTrue(session.is_busy())
            self.assertFalse(any(e['kind'] == 'done' for e in session.drain()))
        session = chat_bridge.ChatSession(ROOT, on_done=done)
        with patch.object(session, '_stream', return_value=True):
            session._run('question')
        self.assertFalse(session.is_busy())
        self.assertEqual(session.drain()[-1]['kind'], 'done')

    def test_busy_reserved_before_worker_starts(self):
        session = chat_bridge.ChatSession(ROOT)
        with patch.object(chat_bridge.threading, 'Thread'):
            session.send_async('question')
            self.assertTrue(session.is_busy())
            session.send_async('duplicate')
        self.assertEqual(session.drain()[0]['kind'], 'error')
        session._busy.release()

    def test_failed_partial_briefing_not_archived(self):
        runner = object.__new__(BriefingRunner)
        runner.pending_date = '2026-09-23'
        runner.store = MagicMock()
        session = chat_bridge.ChatSession(ROOT)
        session.last_text = 'partial briefing'
        runner.on_session_done(session)
        runner.store.put.assert_not_called()
        self.assertIsNone(runner.pending_date)


class MailRegressionTests(unittest.TestCase):
    acc = {'id': 'test', 'host': 'example.invalid', 'email': 'fake', 'password': 'fake'}

    def test_missing_flags_do_not_turn_known_messages_unread(self):
        for response in [('NO', [b'failed']), ('OK', [b'1 (UID 1 FLAGS (\\Seen))'])]:
            with self.subTest(response=response):
                client = MagicMock()
                client.__enter__.return_value = client
                client.uid.side_effect = [('OK', [b'1 2']), response]
                with patch.object(mailbox.imaplib, 'IMAP4_SSL', return_value=client):
                    msgs, err = mailbox.imap_fetch(self.acc, known={'test#1', 'test#2'})
                self.assertIsNone(err)
                self.assertFalse(any(m['unread'] for m in msgs))
                self.assertFalse(any(m['id'] == 'test#2' for m in msgs))

    def test_every_connection_has_a_timeout(self):
        # 没有超时 = 连接死了就无限等。2026-11-28 收信线程就这样卡了两天多
        with patch.object(mailbox.imaplib, 'IMAP4_SSL') as ssl:
            mailbox.imap_probe(self.acc)
        self.assertEqual(ssl.call_args.kwargs.get('timeout'), mailbox.IMAP_TIMEOUT)
        src = (ROOT / 'mailbox.py').read_text(encoding='utf-8')
        self.assertEqual(src.count('imaplib.IMAP4_SSL('), 1)        # 只有 _connect 里那一处
        self.assertNotIn('settimeout(None)', src)

    def test_stuck_fetch_is_abandoned_and_cannot_clobber_the_next(self):
        release = threading.Event()
        calls = []

        def fetch(acc, **_):
            calls.append(1)
            if len(calls) == 1:              # 第一轮:卡在一条死连接上
                release.wait(5)
                return [], 'stale error'
            return [], None

        def wait_idle(f):
            for _ in range(200):
                if not f.state['running']:
                    return
                time.sleep(0.01)

        store = MagicMock()
        store.ids.return_value = set()
        store.merge.return_value = 0
        store.unread_count.return_value = 0
        store.updated.return_value = None
        saved = []
        with patch.object(mailbox, '_read_creds', return_value={'accounts': [self.acc]}), \
                patch.object(mailbox, 'imap_fetch', side_effect=fetch), \
                patch.object(mailbox, '_save_account', side_effect=saved.append):
            f = mailbox.MailFetcher(store)
            self.assertTrue(f.fetch_now())
            self.assertFalse(f.fetch_now())             # 刚开跑:照旧不重复起
            f._started -= mailbox.FETCH_STUCK_SECONDS + 1
            self.assertTrue(f.fetch_now())              # 卡太久:作废,另起一轮
            wait_idle(f)
            self.assertFalse(f.state['running'])
            self.assertIsNotNone(f.state['last'])
            release.set()                               # 卡住的那一轮这才回来
            for t in [t for t in threading.enumerate() if t.name == 'mailfetch']:
                t.join(2)
        self.assertEqual(len(calls), 2)
        self.assertFalse(f.state['running'])
        self.assertNotIn('stale error', ' '.join(f.state['errors']))
        self.assertFalse(any(s.get('last_error') == 'stale error' for s in saved))

    def test_partial_batch_progress_survives_disconnect(self):
        client = MagicMock()
        client.__enter__.return_value = client
        client.select.return_value = ('OK', [])
        client.uid.side_effect = [('OK', []), OSError('disconnected')]
        with patch.object(mailbox.imaplib, 'IMAP4_SSL', return_value=client):
            n, err = mailbox.imap_set_seen_many(self.acc, [str(i) for i in range(1, 902)])
        self.assertEqual(n, 900)
        self.assertIn('disconnected', err)

    def test_seen_endpoint_keeps_successful_prefix_on_error(self):
        # Load just this route: importing server would start real background services.
        tree = ast.parse((ROOT / 'server.py').read_text(encoding='utf-8'))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'api_mail_seen_all')
        fn.decorator_list = []
        backend = MagicMock()
        backend.rate_messages.return_value = [{'id': 'test#1', 'unread': True}, {'id': 'test#2', 'unread': True}]
        backend.is_trash.return_value = False
        backend.mail.patch_many.return_value = ['test#1']
        mailmod = MagicMock()
        mailmod.get_account.return_value = self.acc
        mailmod.imap_set_seen_many.return_value = (1, 'disconnected')
        request = MagicMock()
        request.get_json.return_value = {}
        ns = dict(backend=backend, mailmod=mailmod, request=request, read_prefs=lambda: {}, jsonify=lambda x: x)
        exec(compile(ast.Module(body=[fn], type_ignores=[]), 'server.py', 'exec'), ns)
        result = ns['api_mail_seen_all']()
        backend.mail.patch_many.assert_called_once_with(['test#1'], {'unread': False})
        self.assertEqual(result['done'], 1)
        self.assertFalse(result['ok'])


class CocoaHostTests(unittest.TestCase):
    # PyObjC registers every NSObject subclass in the process-wide Objective-C
    # runtime under its Python name, so two modules defining the same class
    # name make the second import raise objc.error and the app fail to start.

    def test_objc_class_names_are_unique(self):
        seen = {}
        for path in sorted(ROOT.glob('*.py')):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(node, ast.ClassDef) and any(
                        getattr(b, 'attr', getattr(b, 'id', '')).startswith('NS') for b in node.bases):
                    seen.setdefault(node.name, []).append(path.name)
        self.assertTrue(seen)
        self.assertEqual({name: files for name, files in seen.items() if len(files) > 1}, {})

    @unittest.skipUnless(platform_id.IS_MAC, 'Cocoa hosts need PyObjC')
    def test_cocoa_hosts_import_in_one_process(self):
        for path in sorted(ROOT.glob('*_cocoa.py')):
            importlib.import_module(path.stem)


if __name__ == '__main__':
    unittest.main()
