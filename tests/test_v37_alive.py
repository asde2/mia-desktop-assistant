"""Мия 3.7: метки интонации, Silero-процесс, размышление, живая инициатива."""
from __future__ import annotations

import json
import sys
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import numpy as np
import pytest

from app import config as cfgmod
from app import pipeline as pmod
from app.brain import mind, tools
from app.brain.agent import Agent
from app.brain.llm import LLM
from app.voice import commands, silero
from app.voice.expressive import TagFilter, micro_variation, pause_after, split_style, strip_tags
from app.voice.fx import time_stretch
from app.voice.normalize import normalize
from app.voice.tts import TTSEngine, sanitize


# ------------------------------------------------------------- метки и паузы
def test_tags_are_split_hidden_and_survive_chunking() -> None:
    assert split_style("[Игриво] Привет!") == ("playful", "Привет!")
    assert split_style("Просто текст [1]") == (None, "Просто текст [1]")
    assert sanitize("[тепло] Ну, [озорно] привет") == "Ну, привет"
    source = "[игриво] Ого! [тепло] Рада [1] тебя [видеть"
    for size in (1, 2, 5, 100):
        flt = TagFilter()
        out = "".join(flt.feed(source[i:i + size]) for i in range(0, len(source), size)) + flt.flush()
        assert out == "Ого! Рада [1] тебя [видеть"


def test_pauses_and_variation_are_bounded_and_stable() -> None:
    assert pause_after("Ну…", "sad") > pause_after("Да!", "mischievous") > 0
    assert pause_after("") == 0
    assert micro_variation("фраза") == micro_variation("фраза")
    for i in range(200):
        tone, tempo = micro_variation(f"фраза {i}")
        assert abs(tone) <= 0.22 and 0.96 <= tempo <= 1.04


@pytest.mark.parametrize("raw,expected", [
    ("Сейчас 18:30, на улице -5°C.", "Сейчас восемнадцать тридцать, на улице минус пять градусов."),
    ("Осталось 2 минуты и 21 заметка", "Осталось две минуты и двадцать одна заметка"),
    ("Это 1 299 ₽ или $15.", "Это тысяча двести девяносто девять рублей или пятнадцать долларов."),
    ("Версия 3.7.1, GPT-5", "Версия три семь один, джи пи ти пять"),
    ("DeepSeek ответил за 2,5 секунды", "дипсик ответил за две целых пять десятых секунды"),
    ("Пин 0042", "Пин ноль ноль четыре два"),
])
def test_normalize(raw: str, expected: str) -> None:
    assert normalize(raw) == expected


def test_normalize_never_leaves_digits_or_latin() -> None:
    text = normalize("CPU 45%, 192.168.0.1, https v2, 3/4, 10^6, №7, 5-й, 1e9, 99999999999999")
    assert not any(ch.isdigit() or "a" <= ch.lower() <= "z" for ch in text)


def test_time_stretch_changes_length_not_pitch() -> None:
    t = np.arange(48000) / 24000
    tone = (0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    for pace in (0.8, 1.25):
        out = time_stretch(tone, pace)
        assert abs(out.size - tone.size / pace) < 600
        peak = np.argmax(np.abs(np.fft.rfft(out * np.hanning(out.size)))) * 24000 / out.size
        assert abs(peak - 220) < 4


# ------------------------------------------------------------- процесс Silero
@pytest.fixture()
def fake_silero(tmp_path, monkeypatch):
    """Настоящий silero_worker.py, но с поддельным torch."""
    (tmp_path / "torch.py").write_text(textwrap.dedent('''
        import os
        import numpy as np
        class _Tensor:
            def __init__(self, a): self.a = a
            def detach(self): return self
            def cpu(self): return self
            def numpy(self): return self.a
        class _Model:
            speakers = ["xenia", "baya"]
            def to(self, device): print("шум библиотеки в stdout")
            def apply_tts(self, text, speaker, sample_rate, **kw):
                if "сбой" in text: raise ValueError("bad phrase")
                if "крах" in text: os._exit(3)
                n = sample_rate // 2
                return _Tensor(np.sin(np.arange(n) * 0.05).astype("float32") * 0.4)
        class _Importer:
            def __init__(self, path): pass
            def load_pickle(self, *a): return _Model()
        class package: PackageImporter = _Importer
        def set_num_threads(n): pass
        def device(name): return name
    '''), encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    voice = silero.SileroVoice(command=[sys.executable, str(silero.WORKER), "model.pt"])
    yield voice
    voice.close()


def test_silero_worker_protocol_and_recovery(fake_silero) -> None:
    assert fake_silero.say("привет", "xenia").size == 12000
    assert fake_silero.say("тут сбой", "xenia").size == 0
    assert fake_silero.ready and fake_silero.say("дальше", "xenia").size == 12000
    assert fake_silero.say("тут крах", "xenia").size == 0
    assert not fake_silero.ready  # пауза, звучит запасной голос
    fake_silero._blocked_until = 0.0
    assert fake_silero.say("снова", "xenia").size == 12000


def test_tts_prefers_silero_and_falls_back(fake_silero, monkeypatch) -> None:
    engine = TTSEngine()
    engine.silero = fake_silero
    pcm = engine.say("Привет, 5 минут!", style="playful")
    assert engine.last_engine == "silero" and pcm.size and np.isfinite(pcm).all()
    monkeypatch.setattr(engine, "_edge_say", lambda *a: np.zeros(0, np.float32))
    monkeypatch.setattr(engine, "_piper_say", lambda *a: np.ones(100, np.float32) * 0.1)
    assert engine.say("тут крах").size == 100 and engine.last_engine == "piper"


def test_without_silero_old_order_is_kept(monkeypatch) -> None:
    monkeypatch.setattr(silero, "installed", lambda path=None: False)
    assert TTSEngine()._engine_order() == ["edge", "piper", "sapi"]


def test_voice_commands(fake_silero) -> None:
    saved = []
    cfg = SimpleNamespace(voice_speed=1.0, silero_speaker="xenia", save=lambda: saved.append(1))
    tts = SimpleNamespace(speed=1.0, silero=fake_silero, silero_speaker="xenia")
    assert commands.handle("Мия, говори чуть медленнее", cfg, tts)
    assert tts.speed == cfg.voice_speed == 0.9
    assert "Ксюша" in commands.handle("смени голос", cfg, tts) and tts.silero_speaker == "kseniya"
    assert commands.handle("голос Ксения", cfg, tts) and cfg.silero_speaker == "xenia"
    assert commands.handle("говори громче", cfg, tts) is None
    assert commands.handle("смени голос", cfg, SimpleNamespace(silero=SimpleNamespace(ready=False))
                           ).count("install_voice") == 1
    assert len(saved) == 3


# ------------------------------------------------------------- размышление
def test_needs_thinking() -> None:
    for text in ("Почему небо голубое?", "Реши уравнение", "Объясни теорему Пифагора",
                 "Что лучше выбрать? Подумай", "Стоит ли мне менять работу?"):
        assert mind.needs_thinking(text), text
    for text in ("Привет", "Как дела?", "Открой блокнот", "Почему небо голубое, коротко", ""):
        assert not mind.needs_thinking(text), text


class _Server:
    """Мини-DeepSeek: проверяет правило про reasoning_content."""

    def __init__(self, reject_thinking: bool = False) -> None:
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                thinking = body["thinking"]["type"] == "enabled"
                missing = any(m["role"] == "assistant" and "reasoning_content" not in m
                              for m in body["messages"])
                if thinking and (reject_thinking or missing):
                    self.send_response(400); self.end_headers(); self.wfile.write(b"{}")
                    return
                self.send_response(200); self.end_headers()
                used = any(m["role"] == "tool" for m in body["messages"])
                deltas = [{"reasoning_content": "мысль"}] if thinking else []
                if body.get("tools") and not used:
                    deltas.append({"tool_calls": [{"index": 0, "id": "c1", "function": {
                        "name": "calc", "arguments": '{"expression": "2+2"}'}}]})
                else:
                    deltas += [{"content": "[спокой"}, {"content": "но] Четыре."}]
                for delta in deltas:
                    event = {"choices": [{"delta": delta}]}
                    self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"


def _agent(server: _Server) -> Agent:
    agent = Agent(LLM("key", "deepseek-flash", base_url=server.url), "Мия")
    agent.live_mode = agent.thinking_enabled = True
    agent.history = [{"role": "user", "content": "раньше"},
                     {"role": "assistant", "content": "было", "style": "playful"}]
    return agent


def test_thinking_tool_loop_returns_reasoning() -> None:
    server = _Server()
    agent = _agent(server)
    events = list(agent.ask("Реши пример 2+2", fast=True))
    assert events[-1] == ("final", "Четыре.")
    first, second = server.requests
    assert first["thinking"] == {"type": "enabled"} and first["reasoning_effort"] == "high"
    assert "Ты: [игриво] было" in first["messages"][0]["content"]
    assert [m for m in second["messages"] if m["role"] == "assistant"][0]["reasoning_content"] == "мысль"
    assert agent.history[-1] == {"role": "assistant", "content": "Четыре.", "style": "calm"}


def test_thinking_rejection_falls_back_silently() -> None:
    server = _Server(reject_thinking=True)
    agent = _agent(server)
    assert list(agent.ask("Реши пример 2+2"))[-1] == ("final", "Четыре.")
    assert [r["thinking"]["type"] for r in server.requests] == ["enabled", "disabled", "disabled"]
    assert all("reasoning_content" not in m for r in server.requests[1:] for m in r["messages"])


def test_live_lane_has_character_history_and_no_tools() -> None:
    server = _Server()
    agent = _agent(server)
    agent.note_spontaneous("Ты там не уснул?", "playful")
    assert list(agent.ask("Неа, сижу", fast=True))[-1] == ("final", "Четыре.")
    body = server.requests[0]
    assert "tools" not in body and body["thinking"] == {"type": "disabled"}
    assert "характер" in body["messages"][0]["content"] and "[тепло]" in body["messages"][0]["content"]
    assert body["messages"][-2] == {"role": "assistant", "content": "[игриво] Ты там не уснул?"}


# ------------------------------------------------------------- инициатива
def test_initiative_helpers() -> None:
    assert mind.clean_initiative('«[тихо] Уже поздно, а ты всё сидишь.»') == (
        "Уже поздно, а ты всё сидишь.", "night")
    assert mind.clean_initiative("") is None and mind.clean_initiative("х" * 400) is None
    assert mind.activity_label("Code.exe") == "пишет код" and mind.activity_label("abc.exe") == ""


# ------------------------------------------------------------- напоминания
@pytest.fixture()
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(tools.ReminderHub, "_pending", [])
    monkeypatch.setattr(tools.ReminderHub, "_path", None)
    monkeypatch.setattr(tools.ReminderHub, "_started", True)
    return tools.ReminderHub, tmp_path / "reminders.json"


def test_reminders_survive_restart_and_long_delays(hub) -> None:
    reminder, path = hub
    reminder.restore(path)
    assert " в " in tools.timer(minutes=60 * 30, label="пара")
    assert 29.9 < (reminder._pending[0][0] - time.time()) / 3600 < 30.1
    path.write_text(json.dumps([{"when": 1, "label": "чай"},
                                {"when": time.time() + 9000, "label": "пара"}]), encoding="utf-8")
    reminder._pending = []
    reminder.restore(path)
    late, future = reminder._pending
    assert "пока меня не было" in late[1] and late[0] > time.time() and future[1] == "пара"


def test_read_page_refuses_private_addresses() -> None:
    for url in ("http://127.0.0.1/", "http://192.168.0.1", "file:///c:/x", "http://[::1]/", ""):
        assert "не могу открыть" in tools.read_page(url), url


# ------------------------------------------------------------- миграция и конвейер
def test_config_migrates_once(tmp_path, monkeypatch) -> None:
    path = tmp_path / "config.json"
    monkeypatch.setattr(cfgmod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cfgmod, "CONFIG_PATH", path)
    path.write_text(json.dumps({"version": 4, "model": "deepseek-chat", "history_turns": 8,
                                "volume": 0.44}), encoding="utf-8")
    cfg = cfgmod.Config.load()
    assert (cfg.model, cfg.history_turns, cfg.volume) == ("deepseek-flash", 14, 0.44)
    cfg.history_turns = 8
    cfg.save()
    assert cfgmod.Config.load().history_turns == 8


def test_pipeline_speaks_with_tags_and_shows_clean_text(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cfgmod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cfgmod, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(pmod, "HISTORY_PATH", tmp_path / "h.jsonl")
    monkeypatch.setattr(pmod, "LESSONS_PATH", tmp_path / "l.json")
    from app.ui_state import UiState

    cfg = cfgmod.Config(self_learning_enabled=False, system_audio_enabled=False)
    pipe = pmod.Pipeline(cfg, UiState(), silent_warmup=True)
    chat: list[tuple[str, str]] = []
    pipe.on_chat = lambda kind, text: chat.append((kind, text))

    def ask(command, fast=False):
        for piece in ("[уди", "влённо] Ого, это ты! [теп", "ло] Рада слы", "шать. Как день?"):
            yield ("text", piece)
        yield ("final", "Ого, это ты! Рада слышать. Как день?")

    monkeypatch.setattr(pipe.agent, "ask", ask)
    worker = threading.Thread(target=pipe._agent_loop, daemon=True)
    worker.start()
    pipe._submit("расскажи что-нибудь")
    deadline = time.time() + 5
    while time.time() < deadline and not any(kind == "final" for kind, _ in chat):
        time.sleep(0.02)
    time.sleep(0.1)
    pipe._stop.set()
    worker.join(2)
    spoken = []
    while not pipe._speech.empty():
        item = pipe._speech.get_nowait()
        spoken.append((str(item), getattr(item, "style", None)))
    assert spoken == [("Ого, это ты!", "playful"), ("Рада слышать.", "warm"), ("Как день?", "warm")]
    assert "".join(t for k, t in chat if k == "delta") == "Ого, это ты! Рада слышать. Как день?"
    pipe._queue_speech("хвост")
    pipe.stop_speaking()
    assert pipe._speech.empty()


# ------------------------------------------------------------- акцент (3.7.1)
def test_accent_respell_keeps_stress_and_levels() -> None:
    from app.voice.accent import respell

    assert respell("Прив+ет, дорог+ой! В+ечер", 0) == "Прив+ет, дорог+ой! В+ечер"
    assert respell("Прив+ет, дорог+ой! П+ервый в+ечер", 1) == "плив+ет, долог+ой! п+ервый в+ечер"
    assert respell("Р+ыба, г+ород", 2) == "л+иба, к+олод"


def test_pitch_shift_keeps_highs_even() -> None:
    """Регрессия: линейная интерполяция «сворачивала» голос на малых сдвигах."""
    from app.voice.fx import pitch_shift

    t = np.arange(24000) / 24000
    tone = (0.5 * np.sin(2 * np.pi * 7000 * t)).astype(np.float32)
    for semitones in (0.02, 0.3, -0.3, 1.2):
        out = pitch_shift(tone, semitones)[600:-600]
        frames = out[: out.size // 48 * 48].reshape(-1, 48)
        level = np.sqrt((frames ** 2).mean(axis=1))
        assert level.min() / level.max() > 0.9, semitones


def test_accent_commands_and_style_guess(fake_silero) -> None:
    from app.voice.expressive import guess_style

    cfg = SimpleNamespace(voice_speed=1.0, accent_level=1, silero_speaker="kseniya", save=lambda: None)
    tts = SimpleNamespace(speed=1.0, silero=fake_silero, silero_speaker="kseniya", accent_level=1)
    assert commands.handle("акцент сильнее", cfg, tts) and tts.accent_level == 2
    assert commands.handle("Мия, убери акцент", cfg, tts) and cfg.accent_level == 0
    assert commands.handle("говори с акцентом", cfg, tts) and cfg.accent_level == 1
    assert guess_style("Вот это да!") == "playful" and guess_style("Мне так жаль…") == "sad"
    assert guess_style("Обычная фраза.") is None


def test_live_lane_asks_for_tools_without_leaking_marker() -> None:
    class Fake:
        def __init__(self): self.calls = []

        def stream(self, messages, tools=None, **kw):
            self.calls.append(tools)
            pieces = ["[инстр", "ументы]"] if tools is None else ["[спокойно] Нашла."]
            for piece in pieces:
                yield {"type": "text", "text": piece}

    agent = Agent(Fake(), "Мия")
    agent.live_mode = True
    events = list(agent.ask("Кто выиграл вчера матч?"))
    assert agent.llm.calls[0] is None and agent.llm.calls[1] is tools.TOOL_SPECS
    assert events[-1] == ("final", "Нашла.")
    assert "инстр" not in "".join(e[1] for e in events if e[0] == "text")
