import unittest

from server.local_speakers import Tracker, reconcile, match_span


def result(vector, label=0, seconds=4.):
    return {"turns": [{"at": 0., "end": seconds, "speaker": label, "text": "測試"}],
            "voices": [{"speaker": label, "embedding": vector, "seconds": seconds, "spans": [[0., seconds]]}]}


class OnlineSpeakers(unittest.TestCase):
    def test_tentative_hints_do_not_train_or_allocate_confirmed_speakers(self):
        tracker = Tracker()
        self.assertEqual(tracker.hint([1., 0.]), 0)
        self.assertFalse(tracker.profiles)
        self.assertIsNone(tracker.confirm([1., 0.], 0., 1.))
        self.assertEqual(tracker.confirm([1., 0.], 0., 3.), 0)
        self.assertEqual(tracker.hint([.99, .01]), 0)
        self.assertEqual(len(tracker.profiles), 1)
    def test_multiple_short_voice_examples_resolve_one_sentence_without_double_counting(self):
        row = {'at': 0., 'end': 4.}
        self.assertEqual(match_span(row, [(0., 1.8, 3), (2.2, 4., 3)]), 3)
        self.assertIsNone(match_span(row, [(0., 1.8, 3), (0., 1.8, 3)]))
        self.assertIsNone(match_span(row, [(0., 4., 3), (0., 4., 4)]))
    def test_a_b_a_keeps_identity_despite_arbitrary_window_numbers(self):
        tracker = Tracker()
        self.assertEqual(tracker.apply(result([1., 0.], 9), 0, 0)[0]["speaker"], 0)
        self.assertEqual(tracker.apply(result([0., 1.], 9), 6, 6)[0]["speaker"], 1)
        self.assertEqual(tracker.apply(result([.98, .1], 4), 24, 24)[0]["speaker"], 0)
        self.assertEqual(len(tracker.profiles), 2)
        tracker.close()
        self.assertFalse(tracker.profiles or tracker.history)

    def test_short_or_ambiguous_voices_abstain_without_poisoning_clusters(self):
        tracker = Tracker()
        self.assertIsNone(tracker.apply(result(None), 0, 0)[0]["speaker"])
        self.assertIsNone(tracker.apply(result([1., 0.], seconds=.5), 6, 6)[0]["speaker"])
        tracker.apply(result([1., 0.]), 12, 12)
        self.assertIsNone(tracker.apply(result([.61, .79]), 24, 24)[0]["speaker"])
        self.assertEqual(len(tracker.profiles), 1)
        self.assertEqual(tracker.profiles[0], [[1., 0.]])

    def test_overlap_context_bridges_a_short_unvoiced_embedding(self):
        tracker = Tracker()
        tracker.apply(result([1., 0.]), 0, 0)
        rows = tracker.apply(result(None), 2, 4)
        self.assertEqual(rows[0]["speaker"], 0)

    def test_separate_meetings_never_share_profiles(self):
        a, b = Tracker(), Tracker()
        a.apply(result([1., 0.]), 0, 0)
        self.assertEqual(b.apply(result([0., 1.]), 0, 0)[0]["speaker"], 0)
        self.assertEqual(b.profiles[0], [[0., 1.]])

    def test_short_new_voice_accumulates_evidence_then_backfills_prior_unknowns(self):
        tracker = Tracker()
        self.assertIsNone(tracker.apply(result([1., 0.], seconds=1.5), 0, 0)[0]["speaker"])
        self.assertFalse(tracker.profiles)
        self.assertEqual(tracker.apply(result([.8, .6], label=7, seconds=1.5), 6, 6)[0]["speaker"], 0)
        self.assertIn((0., 1.5, 0), tracker.resolved)
        self.assertEqual(len(tracker.profiles), 1)

    def test_repeated_context_cannot_create_new_identity_from_the_same_short_sample(self):
        tracker = Tracker()
        tracker.apply(result([1., 0.], seconds=1.5), 0, 0)
        tracker.apply(result([1., 0.], seconds=1.5), 0, 1.5)
        self.assertFalse(tracker.profiles)

    def test_final_merge_split_uses_evidence_instead_of_equal_raw_numbers(self):
        preview = [{"at": 0., "end": 5., "speaker": 2}, {"at": 5., "end": 10., "speaker": 7}]
        final = [{"at": 0., "end": 5., "speaker": 7}, {"at": 5., "end": 10., "speaker": 2},
                 {"at": 10., "end": 12., "speaker": 9}]
        self.assertEqual([r["speaker"] for r in reconcile(preview, final)], [2, 7, 8])
        merged = [{"at": 0., "end": 10., "speaker": 0}]
        self.assertEqual(reconcile(preview, merged)[0]["speaker"], 8)
