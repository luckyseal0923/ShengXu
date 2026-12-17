import unittest

from server.local_captions import Captions


def span(a, b, key=0):
    return {'at': a, 'end': b, 'speaker': key}


class Sentences(unittest.TestCase):
    def test_new_voice_revises_uncommitted_boundary_without_losing_its_first_word(self):
        c = Captions()
        c.append(bytes(3 * 32000), [span(0., 3.)], lambda *_: False)
        actions = c.append(bytes(32000), [span(2.7, 4., 1)], lambda *_: False)
        self.assertEqual((actions[0]['end'], actions[1]['at']), (2.7, 2.7))
    def test_transport_boundaries_and_short_pauses_keep_a_growing_sentence(self):
        c = Captions()
        first = c.append(bytes(3 * 32000), [span(.3, 2.9)], lambda *_: False)
        self.assertFalse(first[0]['final'])
        second = c.append(bytes(3 * 32000), [span(.3, 3.4), span(3.7, 5.9)], lambda *_: False)
        self.assertEqual([(r['at'], r['end'], r['final']) for r in second], [(.3, 5.9, False)])
        last = c.append(bytes(3 * 32000), [span(6.1, 7.7)], lambda *_: False)
        self.assertEqual([(r['at'], r['end'], r['final']) for r in last], [(.3, 7.7, True)])
        self.assertIsNone(c.finish())
        c.clear()
        self.assertFalse(c.audio)

    def test_speaker_change_closes_old_sentence_before_new_draft(self):
        c = Captions()
        c.append(bytes(3 * 32000), [span(0., 3.)], lambda *_: False)
        actions = c.append(bytes(3 * 32000), [span(3., 3.4), span(3.5, 6., 1)], lambda *_: False)
        self.assertEqual([(a['speaker'], a['final']) for a in actions], [(0, True), (1, False)])

    def test_new_short_unknown_voice_does_not_inherit_previous_speaker(self):
        c = Captions()
        c.append(bytes(3 * 32000), [span(0., 3.)], lambda *_: False)
        actions = c.append(bytes(3 * 32000), [span(3.1, 6., None)], lambda *_: True)
        self.assertEqual([(a['speaker'], a['final']) for a in actions], [(0, True), (None, False)])

    def test_stop_flushes_tail_and_bounded_audio_retains_the_whole_active_sentence(self):
        c = Captions()
        for i in range(7):
            c.append(bytes(3 * 32000), [span(i * 3., (i + 1) * 3.)], lambda *_: False)
        action = c.finish()
        self.assertEqual((action['at'], action['end'], len(action['pcm'])), (0., 21., 21 * 32000))
