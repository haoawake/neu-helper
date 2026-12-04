from collections import Counter
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from triage_eval import store
from triage_eval.label import clean_label, create_app, queue
from triage_eval.sample import sender_group, stratified_order, imap_day

HAS_NUMPY = importlib.util.find_spec('numpy') is not None
HAS_SKLEARN = importlib.util.find_spec('sklearn') is not None


def email(i, owner='zihao', shared=False, ts='2026-10-01T10:00:00-07:00', domain='example.com'):
    return {'id': f'{owner}-{i}', 'owner': owner, 'ts': ts, 'from': f'x <a@{domain}>',
            'domain': domain, 'subject': f'subject {i}', 'snippet': 'body', 'links': [],
            'n_links': 0, 'shared': shared}


class StoreTests(unittest.TestCase):
    def test_gold_is_resolved_per_field(self):
        emails = [email(1), email(2), email(3), email(4)]
        ev = [{'date': '2026-10-02', 'start': '15:00', 'tz': 'ET'}]
        labels = {
            'a': {'zihao-1': {'level': 2, 'category': '学业', 'events': ev},
                  'zihao-2': {'level': 3, 'category': '求职', 'events': []},
                  'zihao-3': {'skip': 'no body'}},
            'b': {'zihao-1': {'level': 1, 'category': '学业', 'events': ev},
                  'zihao-4': {'level': 0, 'category': '广告', 'events': []}},
        }
        adj = {'zihao-2': {'level': 2, 'category': '求职', 'events': []}}
        gold = store.resolve_gold(emails, labels, adj)
        self.assertEqual(gold['zihao-1']['level'], None)
        self.assertEqual(gold['zihao-1']['category'], '学业')
        self.assertEqual(gold['zihao-1']['events'], ev)
        self.assertEqual(gold['zihao-2']['level'], 2)
        self.assertNotIn('zihao-3', gold)
        self.assertEqual(gold['zihao-4']['source'], 'single')

    def test_chronological_split_never_trains_on_the_future(self):
        rows = [email(i, ts=f'2026-10-{i:02d}T00:00:00') for i in range(1, 11)]
        split = store.chrono_split(list(reversed(rows)))
        self.assertEqual([split[f'zihao-{i}'] for i in range(1, 11)],
                         ['train'] * 6 + ['val'] * 2 + ['test'] * 2)

    def test_primary_category_skips_invented_tags(self):
        self.assertEqual(store.primary_category(['账号安全', '系统通知']), '系统通知')
        self.assertEqual(store.primary_category(['自造的']), store.OTHER)


class SampleTests(unittest.TestCase):
    def test_imap_dates_do_not_depend_on_locale(self):
        from datetime import date
        self.assertEqual(imap_day(date(2026, 10, 5)), '05-Oct-2026')

    def test_sender_groups(self):
        self.assertEqual(sender_group('notifications.instructure.com'), 'course')
        self.assertEqual(sender_group('accountprotection.microsoft.com'), 'account')
        self.assertEqual(sender_group('northeastern.edu'), 'university')
        self.assertEqual(sender_group('example.org'), 'other')

    def test_stratified_order_is_balanced_and_reproducible(self):
        cands = ([{'id': f'l{i}', 'from': 'x@linkedin.com', 'ts': '2026-10-01T00:00:00'}
                  for i in range(50)]
                 + [{'id': f'n{i}', 'from': 'x@northeastern.edu', 'ts': '2026-10-01T00:00:00'}
                    for i in range(3)])
        first = stratified_order(cands, seed=1)
        self.assertEqual([c['id'] for c in first], [c['id'] for c in stratified_order(cands, seed=1)])
        top6 = {c['id'][0] for c in first[:6]}
        self.assertEqual(top6, {'l', 'n'})
        self.assertEqual(sum(1 for c in first[:6] if c['id'][0] == 'n'), 3)


def _eml(i: int, day: str) -> bytes:
    return (f"From: Office <office{i}@example.edu>\r\n"
            f"To: student@example.edu\r\n"
            f"Subject: Notice {i}\r\n"
            f"Date: {day}\r\n"
            f"Message-ID: <m{i}@example.edu>\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n\r\n"
            f"Body of notice {i}. Details at https://example.edu/n/{i}\r\n").encode()


class EmlSampleTests(unittest.TestCase):
    def setUp(self):
        import zipfile
        self.dir = tempfile.TemporaryDirectory()
        self.ed = store.EvalDir(Path(self.dir.name) / 'eval')
        self.zip = Path(self.dir.name) / 'export.zip'
        with zipfile.ZipFile(self.zip, 'w') as z:
            z.writestr('outlook_export/a.eml', _eml(1, 'Mon, 05 Oct 2026 10:00:00 -0400'))
            z.writestr('outlook_export/b.eml', _eml(2, 'Tue, 10 Nov 2026 09:30:00 -0500'))
            # Outlook 会把同一封信导成两个文件
            z.writestr('outlook_export/b 4.eml', _eml(2, 'Tue, 10 Nov 2026 09:30:00 -0500'))
            z.writestr('__MACOSX/outlook_export/._a.eml', b'\x00\x05\x16\x07 resource fork')
            z.writestr('outlook_export/.DS_Store', b'junk')

    def tearDown(self):
        self.dir.cleanup()

    def _sample(self, **kw):
        from datetime import date
        from triage_eval.sample import sample
        return sample(self.ed, 'chenxi', 300, date(2026, 9, 1), date(2026, 12, 2),
                      source='eml', path=str(self.zip), log=lambda *_: None, **kw)

    def test_reads_zip_skips_mac_junk_and_is_idempotent(self):
        got = self._sample(shared=1)
        self.assertEqual(got['added'], 2)
        self.assertEqual(got['shared'], 1)
        recs = self.ed.emails()
        self.assertEqual({r['owner'] for r in recs}, {'chenxi'})
        self.assertTrue(all(r['snippet'].startswith('Body of notice') for r in recs))
        self.assertTrue(all(r['links'] for r in recs))
        self.assertEqual(self._sample()['added'], 0)          # 同一份导出再导一次

    def test_bundle_for_owner_has_her_mail_but_not_others_private_mail(self):
        from triage_eval.sample import export_bundle
        self._sample()
        self.ed.add_emails([{'id': 'zihao-1', 'owner': 'zihao', 'shared': False},
                            {'id': 'zihao-2', 'owner': 'zihao', 'shared': True}])
        ids = {e['id'] for e in export_bundle(self.ed, for_owner='chenxi')['emails']}
        self.assertIn('zihao-2', ids)
        self.assertNotIn('zihao-1', ids)
        self.assertEqual(sum(1 for i in ids if i.startswith('chenxi-')), 2)

    def test_does_not_copy_this_machines_profile(self):
        with patch('triage_eval.sample._app_facts', return_value=[{'k': '专业', 'v': 'x'}]):
            self._sample()
        self.assertFalse(self.ed.profiles().get('chenxi'))


class LlmLabelTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.ed = store.EvalDir(self.dir.name)
        rows = [{'id': f'zihao-{i}', 'owner': 'zihao', 'from': 'a@b.edu',
                 'ts': '2026-10-05T10:00:00-07:00', 'subject': f's{i}',
                 'snippet': 'Submit HW by Friday ```x```', 'links': []} for i in range(5)]
        rows.append({'id': 'synthetic-law-1', 'owner': 'synthetic-law', 'from': 'x@y.edu',
                     'ts': '2026-11-03T09:00:00-08:00', 'subject': 'Moot court',
                     'snippet': 'Pairings', 'links': [], 'synthetic': True,
                     'synth': {'intended_level': 3}})
        self.ed.add_emails(rows)
        self.ed.set_profile('zihao', [{'k': '我的专业', 'v': 'DS'}])

    def tearDown(self):
        self.dir.cleanup()

    def test_pack_batches_by_owner_and_hides_generator_intent(self):
        import zipfile
        from triage_eval.llm_label import pack
        out = Path(self.dir.name) / 'p.zip'
        got = pack(self.ed, out, per=2)
        self.assertEqual((got['batches'], got['emails']), (4, 6))
        with zipfile.ZipFile(out) as z:
            names = set(z.namelist())
            self.assertTrue({'PROMPT.md', 'GUIDELINES.md', 'manifest.json'} <= names)
            man = json.loads(z.read('manifest.json'))
            self.assertEqual(man['batch_04']['owner'], 'synthetic-law')
            b1 = z.read('batches/batch_01.md').decode('utf-8')
            self.assertIn('program', b1)
            self.assertIn('2026-10-05 Mon 10:00', b1)       # 按太平洋时间写,不随本机时区变
            self.assertNotIn('```x```', b1)                 # 正文里的围栏不能把格式撑破
            b4 = z.read('batches/batch_04.md').decode('utf-8')
            self.assertIn('2026-11-03 Tue 09:00', b4)       # 11 月 1 日起是太平洋标准时
            self.assertNotIn('intended', z.read('batches/batch_04.md').decode('utf-8'))
            self.assertIn('6 emails in 4 batches', z.read('PROMPT.md').decode('utf-8'))

    def test_import_is_tolerant_and_validates(self):
        from triage_eval.llm_label import import_labels
        text = '\n'.join([
            'batch_01 done: 3 emails', '```jsonl',
            '{"id": "zihao-0", "level": 3, "category": "学业", "events": '
            '[{"date": "2026-10-09", "start": "23:59", "tz": "ET", "kind": "截止"}]}',
            '{"id": "zihao-1", "level": 0, "category": "Promotion", "events": []}',
            '{"id": "zihao-2", "level": 7, "category": "学业"}',
            '{"id": "nobody", "level": 1, "category": "订阅"}',
            '{"id": "zihao-3", "skip": "empty"}', '```'])
        got = import_labels(self.ed, text)
        self.assertEqual(got['imported'], 3)
        self.assertEqual([b[0] for b in got['bad']], ['zihao-2'])
        self.assertEqual(got['unknown'], ['nobody'])
        labs = self.ed.labels('gpt')
        self.assertEqual(labs['zihao-0']['events'][0]['kind'], 'due')
        self.assertEqual(labs['zihao-1']['category'], '广告')
        self.assertEqual(labs['zihao-0']['source'], 'llm')

    def test_refuses_to_write_into_a_humans_file(self):
        from triage_eval.llm_label import import_labels
        with self.assertRaises(ValueError):
            import_labels(self.ed, '{"id": "zihao-0", "level": 1, "category": "订阅"}',
                          annotator='zihao')


class LabelTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.ed = store.EvalDir(self.dir.name)
        self.ed.add_emails([email(1, shared=True), email(2), email(3, owner='chenxi')])

    def tearDown(self):
        self.dir.cleanup()

    def test_queue_puts_shared_first_then_own_mail(self):
        self.assertEqual(queue(self.ed, 'zihao'), ['zihao-1', 'zihao-2'])
        self.assertEqual(queue(self.ed, 'chenxi'), ['zihao-1', 'chenxi-3'])
        self.assertEqual(queue(self.ed, 'someone'), ['zihao-1', 'zihao-2', 'chenxi-3'])

    def test_label_validation(self):
        rec, why = clean_label({'id': 'zihao-1', 'level': 2, 'category': '学业',
                                'events': [{'date': '2026-10-02', 'start': '3:00',
                                            'end': '', 'tz': 'ET', 'kind': 'meet'}]})
        self.assertEqual(rec['events'][0]['start'], '03:00')
        self.assertIsNone(clean_label({'id': 'x', 'category': '学业'})[0])
        self.assertIsNone(clean_label({'id': 'x', 'level': 1, 'category': '不存在'})[0])
        self.assertIsNone(clean_label({'id': 'x', 'level': 1, 'category': '学业',
                                       'events': [{'start': '10:00'}]})[0])

    def test_server_saves_and_never_shows_model_output(self):
        c = create_app(self.ed, 'zihao').test_client()
        item = c.get('/api/item/zihao-1').get_json()
        self.assertNotIn('summary', json.dumps(item))
        r = c.post('/api/label', json={'id': 'zihao-1', 'level': 3, 'category': '学业'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.ed.labels('zihao')['zihao-1']['level'], 3)
        self.assertEqual(c.get('/api/meta').get_json()['done'], ['zihao-1'])


class ModelAnnotatorTests(unittest.TestCase):
    """模型标注员(llm-import 进来的)和人分开:金标先用人的,人没标的才用模型补;
    复核模式存下来的记着出处和改了什么。"""

    def setUp(self):
        from triage_eval.llm_label import import_labels
        self.dir = tempfile.TemporaryDirectory()
        self.ed = store.EvalDir(self.dir.name)
        self.ed.add_emails([email(1, shared=True), email(2), email(3, owner='chenxi')])
        import_labels(self.ed, '\n'.join(
            json.dumps({'id': f'{o}-{i}', 'level': 1, 'category': '订阅', 'events': [],
                        'note': 'model note'}, ensure_ascii=False)
            for o, i in [('zihao', 1), ('zihao', 2), ('chenxi', 3)]), annotator='claude')

    def tearDown(self):
        self.dir.cleanup()

    def test_split_and_human_first_gold(self):
        self.ed.save_label('zihao', {'id': 'zihao-1', 'level': 3, 'category': '学业', 'events': []})
        self.assertEqual(self.ed.model_annotators(), ['claude'])
        self.assertEqual(list(self.ed.all_labels('human')), ['zihao'])
        emails = self.ed.emails()
        gold = store.with_model_fallback(
            emails, store.resolve_gold(emails, self.ed.all_labels('human')),
            self.ed.all_labels('model'))
        self.assertEqual((gold['zihao-1']['level'], gold['zihao-1']['source']), (3, 'single'))
        self.assertEqual(gold['zihao-2']['source'], 'model:claude')
        self.assertEqual(len(gold), 3)

    def test_adjudication_ignores_the_model(self):
        self.ed.save_label('zihao', {'id': 'zihao-1', 'level': 3, 'category': '学业', 'events': []})
        self.assertEqual(queue(self.ed, 'zihao', mode='adjudicate'), [])

    def test_page_cannot_write_into_the_model_file(self):
        with self.assertRaises(ValueError):
            create_app(self.ed, 'claude')
        with self.assertRaises(ValueError):
            create_app(self.ed, 'zihao', prefill='nobody')

    def test_review_mode_prefills_and_records_provenance(self):
        c = create_app(self.ed, 'zihao', prefill='claude').test_client()
        item = c.get('/api/item/zihao-2').get_json()
        self.assertIsNone(item['label'])
        self.assertEqual(item['prefill']['annotator'], 'claude')
        c.post('/api/label', json={'id': 'zihao-2', 'level': 1, 'category': '订阅',
                                   'prefilled': True})
        c.post('/api/label', json={'id': 'zihao-1', 'level': 2, 'category': '学业',
                                   'prefilled': True})
        mine = self.ed.labels('zihao')
        self.assertEqual((mine['zihao-2']['prefill'], mine['zihao-2']['prefill_changed']),
                         ('claude', []))
        self.assertEqual(mine['zihao-1']['prefill_changed'], ['level', 'category'])
        # 再打开一条复核过的:不再预填,存的时候出处还在
        self.assertIsNone(c.get('/api/item/zihao-1').get_json()['label'].get('prefilled'))
        c.post('/api/label', json={'id': 'zihao-1', 'level': 1, 'category': '订阅'})
        self.assertEqual(self.ed.labels('zihao')['zihao-1']['prefill_changed'], [])
        # 没开复核模式、自己独立标的,不带出处
        create_app(self.ed, 'chenxi').test_client().post(
            '/api/label', json={'id': 'chenxi-3', 'level': 0, 'category': '广告'})
        self.assertNotIn('prefill', self.ed.labels('chenxi')['chenxi-3'])


@unittest.skipUnless(HAS_NUMPY, 'numpy not installed')
class MetricTests(unittest.TestCase):
    def test_qwk_and_macro_f1_match_sklearn(self):
        if not HAS_SKLEARN:
            self.skipTest('sklearn not installed')
        from sklearn.metrics import cohen_kappa_score, f1_score
        from triage_eval import metrics
        y = [0, 1, 2, 3, 3, 2, 1, 0, 2, 2, 1]
        p = [0, 2, 2, 1, 3, 2, 0, 0, 3, 2, 1]
        self.assertAlmostEqual(metrics.qwk(y, p),
                               cohen_kappa_score(y, p, weights='quadratic'))
        a = ['学业', '广告', '求职', '学业', '社交']
        b = ['学业', '求职', '求职', '广告', '社交']
        self.assertAlmostEqual(metrics.macro_f1(a, b), f1_score(a, b, average='macro'))
        self.assertAlmostEqual(metrics.cohen_kappa(a, b), cohen_kappa_score(a, b))

    def test_level3_misses(self):
        from triage_eval import metrics
        self.assertAlmostEqual(metrics.fnr3([3, 3, 3, 0], [3, 2, 0, 0]), 2 / 3)
        self.assertAlmostEqual(metrics.severe_miss([3, 3, 3, 0], [3, 2, 0, 0]), 1 / 3)
        self.assertAlmostEqual(metrics.false_alarm([0, 1, 3], [3, 1, 3]), 1 / 2)

    def test_bootstrap_is_reproducible_and_brackets_the_estimate(self):
        import numpy as np
        from triage_eval import metrics
        x = np.array([1.0] * 70 + [0.0] * 30)
        ci = metrics.boot_ci(lambda i: x[i].mean(), len(x), 500, seed=3)
        self.assertEqual(ci, metrics.boot_ci(lambda i: x[i].mean(), len(x), 500, seed=3))
        self.assertLess(ci[0], 0.7)
        self.assertGreater(ci[1], 0.7)

    def test_dropped_time_zone_scores_on_start_but_not_on_absolute_time(self):
        from triage_eval import metrics
        gold = [{'date': '2026-10-06', 'start': '15:00', 'tz': 'ET', 'kind': 'meet'}]
        dropped = [{'date': '2026-10-06', 'start': '15:00', 'tz': '', 'kind': 'meet'}]
        same = [{'date': '2026-10-06', 'start': '12:00', 'tz': 'PT', 'kind': 'meet'}]
        c = metrics.event_counts(gold, dropped, home='PT')
        self.assertEqual(c['start'], (1, 0, 0))
        self.assertEqual(c['instant'], (0, 1, 1))
        c = metrics.event_counts(gold, same, home='PT')
        self.assertEqual(c['instant'], (1, 0, 0))
        self.assertEqual(c['start'], (0, 1, 1))

    def test_unrecognised_zone_never_counts_as_correct(self):
        from triage_eval import metrics
        self.assertIsNone(metrics.instant('2026-10-06', '15:00', 'CST'))


@unittest.skipUnless(HAS_NUMPY, 'numpy not installed')
class RunTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.ed = store.EvalDir(self.dir.name)
        self.ed.add_emails([email(i) for i in range(30)] + [email(99, owner='chenxi')])
        self.ed.set_profile('zihao', [{'k': '我的专业', 'v': '数据科学'}])

    def tearDown(self):
        self.dir.cleanup()

    def test_batches_are_per_owner_and_identical_across_conditions(self):
        from triage_eval import run
        conds = run.conditions(['sonnet', 'haiku'], [True, False])
        jobs = run.plan(self.ed, conds, tzname='UTC-07:00')
        self.assertEqual(len(jobs), 3 * 4)
        sizes = sorted({len(j.emails) for j in jobs})
        self.assertEqual(sizes, [1, 5, 25])
        by_cond = {}
        for j in jobs:
            by_cond.setdefault(j.cond.name, []).append([e['id'] for e in j.emails])
        self.assertEqual(len({json.dumps(v) for v in by_cond.values()}), 1)
        with_p = next(j for j in jobs if j.cond.profile and j.emails[0]['owner'] == 'zihao')
        without = next(j for j in jobs if not j.cond.profile and j.emails[0]['owner'] == 'zihao')
        self.assertIn('数据科学', with_p.prompt)
        self.assertNotIn('数据科学', without.prompt)

    def test_predictions_are_reparsed_from_the_raw_cache(self):
        from triage_eval import run
        job = run.plan(self.ed, run.conditions(['haiku'], [False]), tzname='x')[-1]
        items = [{'i': 1, 'tags': ['账号安全', '诈骗'], 'level': 2, 'summary': 's', 'why': 'w',
                  'links': [], 'events': [{'date': '2026-10-03', 'start': '9:30',
                                           'title': 't', 'kind': 'meet', 'tz': 'ET'}]}]
        path = run.cache_path(self.ed, job.key)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({
            'key': job.key, 'cond': job.cond.name, 'model': 'haiku', 'profile': False,
            'thinking': None, 'effort': '', 'repeat': 0, 'scope': 'all',
            'ids': [e['id'] for e in job.emails], 'raw': json.dumps({'items': items}),
            'secs': 2.0, 'cost': 0.01, 'usage': {'output_tokens': 10}}), encoding='utf-8')
        self.assertTrue(run.cached(self.ed, job))
        (p,) = run.predictions(self.ed)
        self.assertEqual(p['category'], '诈骗')
        self.assertTrue(p['scam'])
        self.assertEqual(p['events'][0]['start'], '09:30')
        self.assertEqual(p['events'][0]['tz'], 'ET')
        self.assertEqual(p['events_gated'], [])


class MaskTests(unittest.TestCase):
    def masker(self, emails, profiles=None, manual=None):
        from triage_eval.mask import Masker, draft
        return Masker(draft(emails, profiles or {}, manual))

    def test_same_entity_same_placeholder_in_mail_and_profile(self):
        e = {**email(1), 'from': '"Bowser, Tori" <t.bowser@northeastern.edu>',
             'subject': 'DS 5110 HW3 due Friday',
             'snippet': 'Hi Zihao, Tori will grade DS5110 HW3. May 3 is the cutoff. '
                        'See https://northeastern.instructure.com/courses/261905/assignments/3457495'}
        profiles = {'zihao': [{'k': '在上的课', 'v': 'DS5110, CS5800'}]}
        m = self.masker([e], profiles)
        x = m.email(e)
        course = m.courses['DS5110']
        self.assertIn(course, x['subject'])
        self.assertEqual(x['snippet'].count(course), 1)
        self.assertIn(course, m.facts(profiles['zihao'])[0]['v'])
        self.assertNotIn('Tori', x['snippet'] + x['from'])
        self.assertNotIn('Zihao', x['snippet'])
        self.assertIn('will grade', x['snippet'])           # 人名区分大小写:will 不是 Will
        self.assertIn('May 3', x['snippet'])                # 月份不当人名
        self.assertIn('[ADDR]@northeastern.edu', x['from'])  # 域名留着,判诈骗要用
        self.assertNotIn('261905', x['snippet'])            # 链接路径、长数字都去掉
        self.assertIn('https://northeastern.instructure.com', x['snippet'])

    def test_organisations_are_not_taken_for_people(self):
        from triage_eval.mask import person_tokens
        self.assertEqual(person_tokens('Bowser, Tori'), ['Tori', 'Bowser'])
        self.assertEqual(person_tokens('Tori Bowser'), ['Tori', 'Bowser'])
        for name in ('LinkedIn Job Alerts', 'Northeastern University', 'Canvas',
                     'no-reply', 'Chase Bank', '招商银行'):
            self.assertEqual(person_tokens(name), [], name)

    def test_manual_entities_and_ignore_list(self):
        e = {**email(1), 'from': 'Mint Mobile <hi@mintmobile.com>',
             'snippet': '你好Tori,27North 的维修在周五。Tori Bowser'}
        m = self.masker([e], manual={'PLACE': [['27north', '27 North']],
                                     'PERSON': [['Tori Bowser', 'Tori', 'Bowser']],
                                     'IGNORE': ['Mint']})
        x = m.email(e)['snippet']
        self.assertNotIn('27North', x)                      # 地点不分大小写
        self.assertNotIn('Tori', x)                         # 汉字后面紧跟的英文名也配得上
        self.assertEqual(x.count('[PERSON_1]'), 2)
        from triage_eval.mask import draft
        self.assertEqual(draft([e], {}, {'IGNORE': ['Mint']})['IGNORE'], ['Mint'])


@unittest.skipUnless(HAS_NUMPY, 'numpy not installed')      # run / generalize 经 metrics 导入 numpy
class GeneralizationRunTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.ed = store.EvalDir(self.dir.name)
        self.ed.add_emails([{**email(1), 'subject': 'DS5110 quiz'},
                            {**email(2, owner='chenxi'), 'subject': 'nursing shift'}])
        self.ed.set_profile('zihao', [{'k': '课', 'v': 'DS5110'}])
        self.ed.set_profile('chenxi', [{'k': '专业', 'v': '护理'}])

    def tearDown(self):
        self.dir.cleanup()

    def test_masked_and_swapped_prompts(self):
        from triage_eval import run
        conds = run.conditions(['haiku'], [True, False], masks=(False, True), swaps=(False, True))
        names = sorted(c.name for c in conds)
        self.assertEqual(names, ['haiku', 'haiku+masked', 'haiku+profile', 'haiku+profile+masked',
                                 'haiku+profile+swap', 'haiku+profile+swap+masked'])
        jobs = {(j.cond.name, j.emails[0]['owner']): j.prompt
                for j in run.plan(self.ed, conds, tzname='UTC')}
        own, masked = jobs[('haiku+profile', 'zihao')], jobs[('haiku+profile+masked', 'zihao')]
        self.assertIn('DS5110', own)
        self.assertNotIn('DS5110', masked)
        self.assertEqual(masked.count('[COURSE_1]'), 2)     # 信里一次、我的情况里一次
        self.assertIn('护理', jobs[('haiku+profile+swap', 'zihao')])
        self.assertIn('DS5110', jobs[('haiku+profile+swap', 'chenxi')])
        self.assertEqual(len(set(jobs.values())), len(jobs))   # 每个条件的 prompt 都不同

    def test_prompt_version_is_stable_and_tracks_the_template(self):
        from unittest.mock import patch
        from triage_eval import run
        v = run.prompt_version()
        self.assertEqual(v, run.prompt_version())
        with patch.dict(store.mailai.TAG_DEFS, {'学业': '改过的定义'}):
            self.assertNotEqual(v, run.prompt_version())


@unittest.skipUnless(HAS_NUMPY and HAS_SKLEARN, 'needs numpy + scikit-learn')
class GeneralizationReportTests(unittest.TestCase):
    def test_report_has_owner_and_transfer_tables(self):
        from triage_eval.report import build
        words = {0: 'sale discount', 1: 'newsletter digest', 2: 'reply meeting', 3: 'deadline submit'}
        with tempfile.TemporaryDirectory() as d:
            ed = store.EvalDir(d)
            mails = []
            for owner in ('zihao', 'chenxi'):
                for i in range(40):
                    lv = i % 4
                    mails.append({**email(i, owner=owner, ts=f'2026-10-{1 + i % 28:02d}T10:00:00-07:00',
                                          domain=f'{owner}{lv}.com'),
                                  'subject': f'{words[lv]} {owner} DS5110'})
            ed.add_emails(mails)
            for e in mails:
                lv = int(e['id'].split('-')[1]) % 4
                ed.save_label(e['owner'], {'id': e['id'], 'level': lv,
                                           'category': '学业' if lv > 1 else '广告', 'events': []})
            path = build(ed, b=20, log=lambda *_: None)
            text = path.read_text(encoding='utf-8')
            metrics = json.loads((path.parent / 'metrics.json').read_text(encoding='utf-8'))
        self.assertIn('## 10. Generalization', text)
        self.assertIn('zihao (prompt developed here)', text)
        self.assertIn('chenxi (held out)', text)
        self.assertIn('other user only', text)
        g = metrics['generalization']
        self.assertEqual(set(g['tfidf']), {'original', 'masked'})
        self.assertEqual(set(g['tfidf']['original']['chenxi']), {'within', 'cross', 'pooled'})
        self.assertGreaterEqual(g['masked_entities']['COURSE'], 1)


def fake_synth_items(persona):
    from triage_eval import synth
    return [{'row': i, 'from_name': f'Sender {i}', 'from_addr': f's{i}@northeastern.edu',
             'subject': f'{persona} subject {i}', 'body': 'Body text with details. ' * 30,
             'sent': '2026-11-10 09:30', 'links': [{'text': 'open', 'url': 'https://x.edu/a'}]}
            for i in range(1, len(synth.plan(persona)) + 1)]


class SynthTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.ed = store.EvalDir(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def generate(self, personas, fake=None):
        from triage_eval import synth
        fake = fake or (lambda persona, model, cwd: (fake_synth_items(persona), 0.01))
        with patch.object(synth, 'call', side_effect=fake):
            return synth.generate(self.ed, personas, ['zihao', 'chenxi'], 'opus',
                                  log=lambda *_: None)

    def test_flip_pairs_assignment_and_no_leak_to_annotators(self):
        from triage_eval import synth
        from triage_eval.label import queue, view
        from triage_eval.sample import export_bundle
        got = self.generate(['nursing', 'architecture'])
        emails = self.ed.emails()
        self.assertEqual(got['added'], 40 + 8)              # 两人各 20 封 + 各 4 封复制件
        flips = [e for e in emails if e['synth']['flip']]
        self.assertEqual(len(flips), 16)
        self.assertTrue(all(e['shared'] for e in flips))   # 翻转对两人都标
        copy = next(e for e in flips if e['synth']['copy_of'] == 'nursing')
        orig = next(e for e in emails if e['id'] == copy['synth']['pair'])
        self.assertEqual(orig['synth']['pair'], copy['id'])
        self.assertEqual(copy['owner'], 'synthetic-architecture')
        self.assertEqual((copy['subject'], copy['snippet']), (orig['subject'], orig['snippet']))
        self.assertEqual(Counter(e['assignee'] for e in emails if not e['shared']),
                         {'zihao': 16, 'chenxi': 16})
        self.assertIn('护理', json.dumps(self.ed.profiles()['synthetic-nursing'], ensure_ascii=False))
        page = json.dumps(view(orig), ensure_ascii=False)
        self.assertNotIn('intended', page)                  # 标注页看不到预计级别
        self.assertNotIn('scenario', page)
        self.assertEqual(len(queue(self.ed, 'chenxi')), 16 + 16)
        bundle = export_bundle(self.ed)                     # 合成邮件全部带给对方
        self.assertEqual(len(bundle['emails']), len(emails))
        self.assertIn('synthetic-nursing', bundle['profiles'])
        again = self.generate(['nursing'], fake=lambda *a: self.fail('不该再调用'))
        self.assertEqual(again['added'], 0)

    def test_failed_persona_is_retried_although_partner_copies_exist(self):
        from triage_eval import synth

        def fake(persona, model, cwd):
            if persona == 'architecture':
                raise RuntimeError('boom')
            return fake_synth_items(persona), 0.0
        got = self.generate(['nursing', 'architecture'], fake)
        self.assertEqual(len(got['failed']), 1)
        self.assertEqual(synth.generated(self.ed), {'nursing'})
        self.assertIn('synthetic-architecture', self.ed.profiles())   # 复制件的主人也有情况
        self.assertEqual(self.generate(['architecture'])['added'], 24)

    def test_generation_prompt_carries_plan_and_profile(self):
        from triage_eval import synth
        p = synth.build_prompt('law')
        self.assertIn('Westlaw', p)
        self.assertIn('20. ', p)
        self.assertIn('Phishing', p)
        self.assertIn('2026-11-02', p)                      # 和真实样本同一段日子
        self.assertIn('Sofia Marchetti', p)                 # 身份写死,不让 CLI 塞的账号顶替
        self.assertEqual(p.count('never use the student'), 4)   # 翻转那几封写成群发

    def test_real_names_in_synthetic_mail_are_flagged(self):
        def fake(persona, model, cwd):
            items = fake_synth_items(persona)
            items[0]['body'] = 'Hi Zihao, please submit by Friday.'
            return items, 0.0
        got = self.generate(['law'], fake)
        self.assertEqual([who for _, who in got['leaked']], ['zihao'])


@unittest.skipUnless(HAS_NUMPY and HAS_SKLEARN, 'needs numpy + scikit-learn')
class SyntheticReportTests(unittest.TestCase):
    def test_synthetic_mail_only_in_its_own_section(self):
        from triage_eval import synth
        from triage_eval.report import build
        with tempfile.TemporaryDirectory() as d:
            ed = store.EvalDir(d)
            ed.add_emails([email(i) for i in range(5)])
            with patch.object(synth, 'call', side_effect=lambda p, m, c: (fake_synth_items(p), 0)):
                synth.generate(ed, ['nursing', 'architecture'], ['zihao'], 'opus',
                               log=lambda *_: None)
            for e in ed.emails():
                lv = (e.get('synth') or {}).get('intended_level')
                ed.save_label('zihao', {'id': e['id'], 'level': 1 if lv is None else lv,
                                        'category': '学业', 'events': []})
            path = build(ed, b=10, log=lambda *_: None)
            text = path.read_text(encoding='utf-8')
            metrics = json.loads((path.parent / 'metrics.json').read_text(encoding='utf-8'))
        self.assertIn('Sampled emails: **5**', text)
        self.assertIn('excluded from Sections 1–11', text)
        self.assertIn('## 12. Synthetic stress test', text)
        self.assertEqual(metrics['dataset']['gold'], 5)
        self.assertEqual(sum(metrics['synthetic']['personas'].values()), 48)
        self.assertAlmostEqual(metrics['synthetic']['intent_vs_gold']['exact'], 1.0)


@unittest.skipUnless(HAS_NUMPY and HAS_SKLEARN, 'needs numpy + scikit-learn')
class ModelGoldReportTests(unittest.TestCase):
    def test_model_gold_is_disclosed_and_validated_on_blind_human_labels(self):
        from triage_eval.llm_label import import_labels
        from triage_eval.report import build
        with tempfile.TemporaryDirectory() as d:
            ed = store.EvalDir(d)
            ed.add_emails([email(i) for i in range(6)])
            import_labels(ed, '\n'.join(json.dumps(
                {'id': f'zihao-{i}', 'level': i % 4, 'category': '学业', 'events': []})
                for i in range(6)), annotator='claude')
            for i in range(3):                       # 人独立标了 3 封
                ed.save_label('zihao', {'id': f'zihao-{i}', 'level': i % 4,
                                        'category': '学业', 'events': []})
            ed.save_label('zihao', {'id': 'zihao-3', 'level': 1, 'category': '学业',
                                    'events': [], 'prefill': 'claude',
                                    'prefill_changed': ['level']})
            text = build(ed, b=10, log=lambda *_: None).read_text(encoding='utf-8')
            human_only = build(ed, b=10, log=lambda *_: None, gold_from='human')
            metrics = json.loads((human_only.parent / 'metrics.json').read_text(encoding='utf-8'))
        self.assertIn('2 gold labels were generated by a model annotator (claude)', text)
        self.assertIn('### 2b. Model annotator vs. human annotators', text)
        self.assertIn('| claude vs zihao | 3 |', text)       # 复核过的那封不算进去
        self.assertIn('1 emails reviewed, 1 (100%) changed', text)
        self.assertEqual(metrics['dataset']['gold'], 4)


class CanvasTruthTests(unittest.TestCase):
    def test_only_single_assignment_mails_that_mention_due(self):
        from triage_eval.canvas_truth import build

        class Client:
            def assignments(self, cid, keep_past_days=30):
                return [{'id': 7, 'name': 'HW5', 'due_utc': '2026-10-29T06:55:00Z'}]

        with tempfile.TemporaryDirectory() as d:
            ed = store.EvalDir(d)
            url = 'https://northeastern.instructure.com/courses/261905/assignments/7'
            due = {**email(1, domain='instructure.com'),
                   'snippet': f'Assignment Created - HW5. due: Oct 28 at 11:55pm {url}'}
            graded = {**email(2, domain='instructure.com'),
                      'snippet': f'Submission Posted: HW5 graded {url}'}
            ed.add_emails([due, graded])
            rows = build(ed, client=Client())
        self.assertEqual([r['id'] for r in rows], ['zihao-1'])


if __name__ == '__main__':
    unittest.main()
