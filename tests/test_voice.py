"""Uri's voice: what he says out loud, voice commands, and finding the owner's voice channel."""
import unittest

from app import ask, voice


class Speech(unittest.TestCase):
    def test_cleanup_reads_naturally(self):
        t = voice.speech_text("Good afternoon, sir. Here's where things stand.\n• **Swing** is long QQQ · **+$52.00**\n"
                              "-# small print\n✅ `Nov 30` P&L **−$3.10**, fills 0.7 bp better · VIX 22.4 at 10:30 ET <@123>")
        self.assertEqual(t, "Good afternoon, sir. Here's where things stand. Swing is long Q Q Q, up $52.00. "
                            "Nov 30 P and L down $3.10, fills 0.7 basis points better, the VIX 22.4 at 10:30 Eastern.")
        self.assertNotIn("small print", t)

    def test_long_replies_are_cut_politely(self):
        t = voice.speech_text(". ".join(f"Sentence number {i} about the bots" for i in range(60)))
        self.assertLessEqual(len(t), voice.MAX_CHARS + 40)
        self.assertTrue(t.endswith("The rest is in the chat, sir."))

    def test_empty(self):
        self.assertEqual(voice.speech_text("-# only small print"), "")


class Commands(unittest.TestCase):
    def test_voice_commands(self):
        for q, want in (("join voice", "join"), ("hey uri, hop in the vc", "join"), ("come into the call", "join"),
                        ("join me", "join"), ("leave voice", "leave"), ("you can hang up now", "leave"),
                        ("stop talking", "stop"), ("be quiet uri", "stop"), ("how are we doing today", None)):
            self.assertEqual(ask.parse(q).voice, want, q)
        r = ask.answer(ask.parse("join voice"), None)
        self.assertEqual((r.text, r.voice), ("", "join"))


class Customize(unittest.TestCase):
    def test_voice_commands_parse(self):
        for q, want in (("use the thomas voice", "set:thomas"), ("switch your voice to sonia", "set:sonia"), ("talk like christopher", "set:christopher"),
                        ("list voices", "list"), ("what voices do you have", "list"), ("what voice are you using", "current"),
                        ("speak a bit faster", "faster"), ("slow down", "slower"), ("deeper voice please", "deeper"),
                        ("reset your voice", "reset"), ("say something", "test")):
            self.assertEqual(ask.parse(q).voice, want, q)

    def test_adjust_and_limits(self):
        st = dict(voice.DEFAULTS)
        st = voice.adjust(st, "set:andrew"); self.assertEqual(st["voice"], "andrew")
        for _ in range(10):
            st = voice.adjust(st, "faster")
        self.assertEqual(st["rate"], voice.RATE_RANGE[1])
        st = voice.adjust(st, "deeper"); self.assertEqual(st["pitch"], -5)
        self.assertEqual(voice.adjust(st, "reset"), voice.DEFAULTS)
        self.assertEqual(voice.settings_from('{"voice": "nobody", "rate": 15}'), {"voice": "ryan", "rate": 15, "pitch": 0})
        self.assertIn("**Andrew** (American, warm and confident), speed +40%, pitch -5 Hz", voice.describe(st))

    def test_saved_across_restarts(self):
        class Store:
            kv = {}
            def fleet(self, k): return self.kv.get(k)
            def set_fleet(self, k, v): self.kv[k] = v
        store = Store()
        voice.Voice(None, 1, store=store).change("set:sonia")
        self.assertEqual(voice.Voice(None, 1, store=store).settings()["voice"], "sonia")


class Channel(unittest.TestCase):
    def test_finds_the_owners_channel(self):
        class Ch:
            def __init__(self, cid, who):
                self.id, self.voice_states = cid, {u: object() for u in who}

        class Guild:
            voice_channels = [Ch(1, [5]), Ch(2, [7, 9])]
            stage_channels = []
        v = voice.Voice(client=None, owner_id=7)
        self.assertEqual(v.owner_channel(Guild()).id, 2)
        self.assertIsNone(voice.Voice(None, 42).owner_channel(Guild()))
        self.assertIsNone(v.owner_channel(None))


if __name__ == "__main__":
    unittest.main()
