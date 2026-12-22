"""Мия 4.3: иностранные голоса, языки в одной фразе и команды."""
from __future__ import annotations

import subprocess
import sys
import textwrap
from types import SimpleNamespace

import numpy as np
import pytest

from app.brain.agent import Agent
from app.pipeline import SentenceStreamer
from app.voice import languages as lng
from app.voice.foreign import WORKER, ForeignVoice
from app.voice.stt import STT
from app.voice.tts import SAMPLE_RATE, TTSEngine

ALL = ("en", "de", "ja", "ko", "zh")


def split(text, **kw):
    return lng.split_speech(text, available=kw.pop("available", ALL), **kw)


@pytest.mark.parametrize("text,langs", [
    ("Привет! Как дела?", ["ru"]), ("Открыла Visual Studio Code и YouTube.", ["ru"]), ("Сейчас 15:20.", ["ru"]),
    ("По-японски это こんにちは。", ["ru", "ja"]), ("Говорят 안녕하세요, вот так.", ["ru", "ko", "ru"]),
    ("Кошка — 猫 по-китайски.", ["ru", "zh", "ru"]), ("你好 nǐ hǎo (ни хао) — привет", ["zh", "ru"]),
    ("Он сказал: I love you very much.", ["ru", "en"]), ("Скажи: Guten Morgen, wie geht es dir?", ["ru", "de"]),
    ("Hello, how are you?", ["en"]), ("Ich liebe dich.", ["de"]), ("我喜欢 Python 和 C++。", ["zh"]),
    ("東京へ行きます。", ["ja"]), ("OK.", ["ru"]), ("Слово Mädchen среднего рода.", ["ru", "de", "ru"]),
])
def test_every_piece_gets_its_language(text, langs) -> None:
    assert [lang for lang, _ in split(text)] == langs


def test_mode_and_hint_decide_ambiguous_pieces() -> None:
    assert split("Cat.", mode="en") == [("en", "Cat.")]
    assert split("5:30!", mode="de")[0][0] == "de"
    assert split("東京。", mode="ja")[0][0] == "ja"
    assert [x for x, _ in split("Кошка — cat.", hint="en")] == ["ru", "en"]
    assert [x for x, _ in split("Кошка — cat.")] == ["ru"]
    assert split("猫", hint="ja")[0][0] == "ja" and split("猫", mode="ja", hint="zh")[0][0] == "zh"
    assert [x for x, _ in split("Это 猫.", available=("en",))] == ["ru"]
    assert split("Просто OK, поехали", mode="en")[0][0] == "ru" and split("  ") == []


@pytest.mark.parametrize("text,code", [
    ("Мия, говори по-английски", "en"), ("давай поговорим на японском", "ja"), ("говори со мной по-корейски!", "ko"),
    ("переключись на немецкий язык", "de"), ("давай по-китайски", "zh"), ("говори на китайском языке", "zh"),
    ("говори по-русски", "ru"), ("вернись на русский", "ru"), ("давай снова на русском", "ru"), ("обратно на русский", "ru"),
    ("Speak English, please", "en"), ("let's speak Russian", "ru"), ("说中文吧", "zh"), ("日本語で話して", "ja"),
    ("한국어로 말해 줘", "ko"), ("Sprich bitte auf Deutsch", "de"), ("теперь говори по-английски", "en"),
])
def test_switch_commands(text, code) -> None:
    assert lng.requested(text) == code


@pytest.mark.parametrize("text", [
    "а по-английски?", "как по-японски кошка", "давай китайский", "учить китайский", "скажи по-немецки привет",
    "урок китайского", "мне задали английский", "он говорит по-английски лучше меня", "русский", "верни китайский акцент",
    "говори с акцентом", "говори медленнее", "привет", "переведи на английский: я дома", "по-английски",
])
def test_not_a_switch(text) -> None:
    assert lng.requested(text) is None


def test_hint_comes_from_the_last_named_language() -> None:
    assert lng.mentioned("Как по-японски «кошка»?") == "ja"
    assert lng.mentioned("переведи с английского на немецкий") == "de"
    assert lng.mentioned("как дела по-русски") == ""


def test_wake_and_stop_in_other_languages() -> None:
    assert lng.strip_wake("米娅，你好吗？", "zh") == (True, "你好吗")
    assert lng.strip_wake("ミア、元気？", "ja") == (True, "元気")
    assert lng.strip_wake("Mia, what time is it?", "en") == (True, "what time is it")
    assert lng.strip_wake("Hey Mia, sing!", "en")[0] and lng.strip_wake("Wie geht's, Mia?", "de")[0]
    assert not lng.strip_wake("Miami is hot", "en")[0] and not lng.strip_wake("bohemia", "en")[0]
    assert not lng.strip_wake("Mia, hi", "ru")[0]
    assert lng.is_stop("Stop!", "en") and lng.is_stop("停。", "zh") and not lng.is_stop("don't stop the music", "en")


def test_streamer_cuts_asian_sentences() -> None:
    streamer = SentenceStreamer()
    out = streamer.feed("你好！今天天气很好。「走吧。」他说。")
    assert out + streamer.flush() == ["你好！", "今天天气很好。", "「走吧。」他说。"]
    assert SentenceStreamer().feed("Привет! Как") == ["Привет!"]


class FakeForeign:
    def __init__(self, ready=ALL, rate=44100):
        self.ready, self.rate, self.said, self.warmed = ready, rate, [], []

    def languages(self):
        return self.ready

    def warm(self, lang):
        self.warmed.append(lang)

    def speak(self, text, lang, voice, speed=1.0):
        self.said.append((lang, text, voice, speed))
        t = np.arange(self.rate) / self.rate
        return (0.02 + 0.3 * np.sin(2 * np.pi * 440 * t)).astype("f4"), self.rate

    def close(self):
        pass


def engine(**kw):
    tts = TTSEngine()
    tts.foreign = FakeForeign(**kw)
    tts._engine_order = lambda: ["sapi"]
    tts.russian = []
    tts._run = lambda name, text, profile=None: (tts.russian.append(text), np.full(2400, 0.1, "f4"))[1]
    return tts


def test_mixed_phrase_uses_both_voices_and_keeps_pitch() -> None:
    tts = engine()
    pcm = tts.say("По-японски это 「こんにちは」, запомнил?", style="playful")
    assert [x[:2] for x in tts.foreign.said] == [("ja", "こんにちは")] and len(tts.russian) == 2
    assert pcm.dtype == np.float32 and np.abs(pcm).max() <= 0.98
    voice = tts.say_foreign("Hello there", "en")
    assert abs(voice.size - SAMPLE_RATE) < 5
    spectrum = np.abs(np.fft.rfft(voice * np.hanning(voice.size)))
    assert abs(int(np.argmax(spectrum[20:])) + 20 - 440) <= 2
    said = len(tts.foreign.said)
    tts.say_foreign("Hello there", "en")
    assert len(tts.foreign.said) == said  # из кэша


def test_loudness_matches_russian_voice() -> None:
    pcm = engine().say_foreign("Hello there", "en")
    assert 0.09 < float(np.sqrt(np.mean(pcm[500:-500] ** 2))) < 0.13


def test_without_voices_everything_is_as_before() -> None:
    tts = engine(ready=())
    tts.say("По-японски это こんにちは.")
    assert tts.foreign.said == [] and tts.russian == ["По-японски это こんにちは."]


def test_broken_foreign_voice_falls_back() -> None:
    tts = engine()
    tts.foreign.speak = lambda *a, **k: (np.zeros(0, "f4"), 0)
    assert tts.say("Hello, how are you?").size and tts.russian == ["Hello, how are you?"]


def make_cfg():
    return SimpleNamespace(speak_language="ru", foreign_voice="F2", saved=0, save=lambda: None)


def test_commands_switch_and_explain() -> None:
    cfg, tts = make_cfg(), engine()
    assert "speak English" in lng.handle("говори по-английски", cfg, tts)
    assert cfg.speak_language == tts.language == "en" and tts.foreign.warmed == ["en"]
    assert "F5" == (lng.handle("смени иностранный голос", cfg, tts) and cfg.foreign_voice)
    assert lng.handle("иностранный голос 3", cfg, tts) and tts.foreign_voice == "F3"
    assert "корейский" in lng.handle("на каких языках ты говоришь?", cfg, tts)
    assert "по-русски" in lng.handle("говори по-русски", cfg, tts) and tts.language == "ru"
    bare = engine(ready=())
    assert "install_languages" in lng.handle("говори по-японски", cfg, bare) and bare.language == "ru"
    assert "не установлен" in lng.handle("говори по-китайски", cfg, engine(ready=("en",)))
    assert lng.handle("как дела", cfg, tts) is None


def test_model_is_told_the_language() -> None:
    seen = []

    class Brain:
        enabled = True

        def stream(self, messages, *a, **k):
            seen.append(messages)
            yield ("text", "[игриво] Hi!")

    agent = Agent(Brain(), "Мия", 4, 6)
    agent._stream_once = lambda messages, *a, **k: _once(seen, messages)
    agent.live_mode = True
    list(agent.ask("привет"))
    assert "Языки:" not in seen[-1][0]["content"] and seen[-1][-1]["content"] == "привет"
    agent.voice_languages, agent.language = (lambda: ALL), "en"
    list(agent.ask("привет"))
    assert "НА АНГЛИЙСКОМ" in seen[-1][0]["content"] and "английском" in seen[-1][-1]["content"]
    assert all("Ответь на" not in str(item["content"]) for item in agent.history)


def _once(seen, messages):
    seen.append(messages)
    yield ("text", "[игриво] Hi!")
    return "[игриво] Hi!", [], None


def test_ear_chooses_between_two_languages() -> None:
    calls = []

    class Model:
        def detect_language(self, audio):
            return "fr", 0.6, [("fr", 0.6), ("en", 0.3), ("ru", 0.1)]

        def transcribe(self, audio, **kw):
            calls.append((kw["language"], kw["initial_prompt"]))
            return [SimpleNamespace(text="hi")], None

    stt = STT()
    stt._model = Model()
    audio = np.full(16000, 0.2, "f4")
    stt.transcribe(audio)
    stt.second_language = "en"
    stt.transcribe(audio)
    assert [c[0] for c in calls] == ["ru", "en"] and "Mia" in calls[1][1]


FAKE = """
    import types, sys, numpy as np
    sys.path.insert(0, r"{root}")
    class Processor:
        def validate_text(self, text): return "☃" not in text, [c for c in "☃" if c in text]
    class TTS:
        sample_rate = 44100
        def __init__(self, model, model_dir, auto_download, intra_op_num_threads):
            assert model == "supertonic-3" and auto_download is False
            self.model = types.SimpleNamespace(text_processor=Processor())
        def get_voice_style(self, voice_name): return voice_name
        def synthesize(self, text, voice_style, total_steps, speed, silence_duration, lang):
            assert "☃" not in text
            if text == "boom": raise ValueError("нет")
            print("мусор библиотеки")
            return np.full((1, len(text) * 10), 0.25, "f4"), np.array([1.0])
    sys.modules["supertonic"] = types.SimpleNamespace(TTS=TTS)
    import runpy
    sys.argv = ["w", "dir", "none.onnx"]
    runpy.run_path(r"{worker}", run_name="__main__")
"""


def test_worker_protocol(tmp_path) -> None:
    script = tmp_path / "fake.py"
    script.write_text(textwrap.dedent(FAKE).format(root=WORKER.parents[2], worker=WORKER), encoding="utf-8")
    voice = ForeignVoice(command=[sys.executable, str(script)], languages=ALL)
    try:
        pcm, rate = voice.speak("안녕☃", "ko", "F2")
        assert rate == 44100 and pcm.size == 30 and abs(float(pcm[0]) - 0.25) < 1e-6
        assert voice.speak("boom", "en", "F2")[0].size == 0  # одна плохая фраза не роняет процесс
        assert voice.speak("你好", "zh", "F2")[0].size == 0  # нет китайской модели, остальные живы
        assert voice.speak("hello", "en", "F2")[0].size == 50
        proc = voice._proc
    finally:
        voice.close()
    assert proc.poll() is not None


def test_dead_worker_is_silent_and_blocked() -> None:
    voice = ForeignVoice(command=[sys.executable, "-c", "pass"], languages=ALL)
    assert voice.speak("hi", "en", "F2")[0].size == 0 and voice.languages() == ()


def test_installed_only_when_every_file_is_there(tmp_path) -> None:
    assert ForeignVoice(tmp_path, tmp_path / "x.onnx").languages() == ()


def test_installer_and_worker_compile() -> None:
    root = WORKER.parents[2]
    assert subprocess.call([sys.executable, "-m", "py_compile", str(WORKER), str(root / "tools" / "install_languages.py")]) == 0
    assert "install_languages.py" in (root / "install_languages.bat").read_text(encoding="ascii")
