"""Configuration for the desktop assistant, stored as JSON next to the app."""
from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
CONFIG_PATH = CONFIG_DIR / "config.json"
LOG_DIR = ROOT / "logs"
MEMORY_PATH = CONFIG_DIR / "memory.json"
HISTORY_PATH = CONFIG_DIR / "history.jsonl"
LESSONS_PATH = CONFIG_DIR / "lessons.json"
NOTES_PATH = CONFIG_DIR / "notes.json"
REMINDERS_PATH = CONFIG_DIR / "reminders.json"
MUSIC_DIR = ROOT / "music"
CONFIG_VERSION = 4

DEFAULT_ALLOWED_ROOTS = [
    str(Path(os.path.expanduser("~")) / "Desktop"),
    str(Path(os.path.expanduser("~")) / "Documents"),
    str(Path(os.path.expanduser("~")) / "Downloads"),
    str(Path(os.path.expanduser("~")) / "Pictures"),
    str(ROOT),
]


@dataclass
class Config:
    version: int = CONFIG_VERSION
    # identity
    name: str = "Мия"
    wake_words: list[str] = field(
        default_factory=lambda: [
            "мия", "миа", "мие", "мию", "мия тян", "мия-тян", "мия тян",
            "мия-сан", "кити", "дипсик", "дип сик",
        ]
    )

    # voice output
    voice: str = "ru-RU-SvetlanaNeural"
    rate: str = "+6%"
    tts_engine: str = "auto"          # auto | piper | edge | sapi
    volume: float = 0.62              # 0..1 playback gain
    voice_enabled: bool = True        # off = bubble only, silent
    voice_full_answers: bool = False  # True = озвучивать длинные ответы полностью (до 1200 символов)
    fast_voice_enabled: bool = True   # Мия 3.5: короткий быстрый режим для лёгких голосовых реплик
    output_device: int | None = None

    # voice character (soft anime timbre)
    voice_pitch: str = "+22Hz"        # edge-tts native pitch offset
    voice_semitones: float = 1.6      # pitch-up for offline Piper/SAPI
    # Мия 3.6: голос меняется по настроению/обиде (тон, темп, громкость, дрожь)
    voice_emotion_enabled: bool = True
    voice_emotion_strength: float = 1.0   # 0 = ровный голос; 1 обычная; 2 подчёркнуто
    # Мия 3.7: живой голос Silero (ставится через install_voice.bat)
    silero_speaker: str = "kseniya"       # kseniya | baya | xenia
    silero_semitones: float = 0.3         # насколько голос выше исходного
    accent_level: int = 1                 # китайский акцент: 0 нет, 1 лёгкий, 2 сильный
    # Мия 4.3: иностранные голоса (ставятся через install_languages.bat)
    speak_language: str = "ru"            # ru | en | zh | ja | ko | de
    foreign_voice: str = "F2"             # F1..F5
    accent_migrated: bool = False
    clean_voice_migrated: bool = False
    voice_speed: float = 1.0              # общий темп речи, 0.7..1.4

    # system audio (WASAPI loopback): the mascot hears what the PC plays
    system_audio_enabled: bool = True
    system_audio_seconds: float = 12.0

    # voice input
    stt_model: str = "small"
    stt_compute: str = "int8"
    stt_threads: int = 6
    # Мия 3.4: потоковые частичные гипотезы и быстрый VAD-конец фразы
    stt_streaming: bool = True
    stt_partial_interval_ms: int = 300
    stt_fast_silence_ms: int = 480
    input_device: int | None = None
    vad_threshold: float = 0.022
    vad_silence_ms: int = 1000
    vad_min_speech_ms: int = 260
    vad_max_utterance_s: float = 20.0
    mic_on_start: bool = True
    dialog_window_s: float = 32.0
    show_heard: bool = True          # echo what the microphone understood (debug/feedback)

    # hotkeys (empty string disables)
    hotkey_mic: str = "ctrl+alt+m"
    hotkey_voice: str = "ctrl+alt+v"
    hotkey_volume_up: str = "ctrl+alt+up"
    hotkey_volume_down: str = "ctrl+alt+down"
    hotkey_scale_up: str = "ctrl+alt+="
    hotkey_scale_down: str = "ctrl+alt+-"
    hotkey_push_to_talk: str = ""

    # window
    always_on_top: bool = True
    wander_enabled: bool = True
    render_mode: str = "3d"          # "3d" (three.js model) or "photo" (sprite)
    ui_scale: float = 1.0
    opacity: float = 1.0
    position: list[int] | None = None

    # vision (looking at the screen)
    vision_enabled: bool = True
    vision_model: str = "deepseek-flash"   # model with image input support
    vision_max_width: int = 1600           # screenshot is downscaled to this width
    vision_jpeg_quality: int = 82

    # brain
    model: str = "deepseek-flash"
    history_turns: int = 8
    max_tool_steps: int = 30
    temperature: float = 0.6
    persist_dialog: bool = True
    # Мия 3.0: она сама учится на опыте (уроки в config/lessons.json)
    self_learning_enabled: bool = True
    self_learning_max_per_turn: int = 2
    # Мия 3.0: собственный композитор (MIDI + WAV в music/)
    music_enabled: bool = True
    # Мия 3.0: заметки/дела, погода, перевод
    notes_enabled: bool = True
    city: str = "Москва"
    weather_enabled: bool = True
    translate_enabled: bool = True
    diary_enabled: bool = True
    # Мия 3.4: собственное настроение и юмор Мии (пошлые/чёрные — по настройке)
    humor_enabled: bool = True
    humor_adult: bool = True
    humor_dark: bool = True
    humor_spontaneous_enabled: bool = True
    # Характер свободный: темп шуток задаёт её настроение; 0 = без лимита.
    humor_spontaneous_min_minutes: float = 4.0
    humor_spontaneous_max_per_day: int = 0
    humor_quips_enabled: bool = True
    humor_quip_cooldown_minutes: float = 1.0
    humor_quips_max_per_day: int = 0
    # Служебный маркер одноразовой миграции старых дефолтов темпа 3.4.
    humor_pace_migrated: bool = True
    # Мия 3.5: память разговоров/предпочтений и мягкие напоминания о паузе
    dialog_memory_enabled: bool = True
    break_reminders_enabled: bool = True
    break_after_minutes: int = 45
    break_cooldown_minutes: int = 5
    break_idle_reset_seconds: int = 300
    break_max_per_day: int = 100
    # Мия 3.6: собственная инициатива — сама заговорить, когда пользователь занят
    initiative_enabled: bool = True
    initiative_chance: float = 0.55
    initiative_cooldown_minutes: float = 2.0
    initiative_first_delay_seconds: float = 55.0
    initiative_poll_seconds: float = 30.0
    initiative_after_user_silence_seconds: float = 20.0
    initiative_max_per_day: int = 0
    # Мия 3.7: живой разговор — характер, метки интонации, размышление
    live_mode: bool = True
    thinking_enabled: bool = True
    smart_model: str = ""                 # модель для сложных вопросов; пусто = model
    body_enabled: bool = True             # Мия 4.0: эмоции и жесты 3D-модели
    life_enabled: bool = True             # помнит планы, живёт своей жизнью, здоровается сама
    quiet_fullscreen: bool = True         # молчит во время игр, фильмов и презентаций
    hotkey_explain: str = "ctrl+alt+e"    # объяснить скопированный текст
    hotkey_fix: str = "ctrl+alt+r"        # исправить скопированный текст
    initiative_llm: bool = True           # сама придумывает, что сказать
    mind_migrated: bool = False

    # direct desktop automation (mouse, keyboard, windows, chats) — no PowerShell
    desktop_enabled: bool = True
    chat_enabled: bool = True
    chat_profiles: dict[str, dict] = field(default_factory=dict)

    # safe auto-replies in the currently visible chat (off until explicitly armed)
    chat_autoreply_enabled: bool = True
    # owner-only permission: changed exclusively by the physical tray toggle
    autoreply_user_enabled: bool = False
    autoreply_general_knowledge: bool = True
    autoreply_interval: float = 7.0
    autoreply_max_per_minute: int = 5

    # system
    autostart: bool = True
    allowed_roots: list[str] = field(default_factory=lambda: list(DEFAULT_ALLOWED_ROOTS))
    confirm_destructive: bool = True

    def __post_init__(self) -> None:
        # Допустимые пределы новых полей потокового STT. Старые конфиги без
        # этих полей получают defaults датакласса; некорректные значения
        # приводятся к безопасным границам, а не роняют запуск.
        self.stt_streaming = bool(self.stt_streaming)
        self.fast_voice_enabled = bool(self.fast_voice_enabled)
        self.voice_emotion_enabled = bool(getattr(self, "voice_emotion_enabled", True))
        try:
            emotion_strength = float(getattr(self, "voice_emotion_strength", 1.0))
            if not math.isfinite(emotion_strength):
                emotion_strength = 1.0
        except (TypeError, ValueError):
            emotion_strength = 1.0
        self.voice_emotion_strength = max(0.0, min(2.0, emotion_strength))
        try:
            interval = int(self.stt_partial_interval_ms)
        except (TypeError, ValueError):
            interval = 300
        self.stt_partial_interval_ms = max(100, min(2000, interval))
        try:
            fast_silence = int(self.stt_fast_silence_ms)
        except (TypeError, ValueError):
            fast_silence = 480
        self.stt_fast_silence_ms = max(200, min(3000, fast_silence))
        # Мия 3.4–3.5: юмор и характер — мягкая валидация, старые конфиги получают defaults.
        for name in (
            "humor_enabled", "humor_adult", "humor_dark", "humor_spontaneous_enabled",
            "humor_quips_enabled", "dialog_memory_enabled", "break_reminders_enabled",
            "humor_pace_migrated",
            "initiative_enabled",
        ):
            setattr(self, name, bool(getattr(self, name, True)))
        try:
            cooldown = float(self.humor_spontaneous_min_minutes)
        except (TypeError, ValueError):
            cooldown = 4.0
        self.humor_spontaneous_min_minutes = max(0.0, min(1440.0, cooldown))
        try:
            per_day = int(self.humor_spontaneous_max_per_day)
        except (TypeError, ValueError):
            per_day = 0
        self.humor_spontaneous_max_per_day = max(0, min(10000, per_day))
        try:
            quip_cooldown = float(self.humor_quip_cooldown_minutes)
        except (TypeError, ValueError):
            quip_cooldown = 1.0
        self.humor_quip_cooldown_minutes = max(0.0, min(1440.0, quip_cooldown))
        try:
            quip_per_day = int(self.humor_quips_max_per_day)
        except (TypeError, ValueError):
            quip_per_day = 0
        self.humor_quips_max_per_day = max(0, min(10000, quip_per_day))
        # Мия 3.5: пауза — мягкие пределы, без жёсткого малого лимита.
        try:
            break_after = int(self.break_after_minutes)
        except (TypeError, ValueError):
            break_after = 45
        self.break_after_minutes = max(1, min(240, break_after))
        try:
            break_cooldown = int(self.break_cooldown_minutes)
        except (TypeError, ValueError):
            break_cooldown = 5
        self.break_cooldown_minutes = max(0, min(240, break_cooldown))
        try:
            break_idle = int(self.break_idle_reset_seconds)
        except (TypeError, ValueError):
            break_idle = 300
        self.break_idle_reset_seconds = max(30, min(7200, break_idle))
        try:
            break_per_day = int(self.break_max_per_day)
        except (TypeError, ValueError):
            break_per_day = 100
        self.break_max_per_day = max(0, min(10000, break_per_day))
        # Мия 3.7: живой голос и разговор.
        for name in ("live_mode", "thinking_enabled", "initiative_llm", "mind_migrated",
                     "body_enabled", "life_enabled", "quiet_fullscreen"):
            setattr(self, name, bool(getattr(self, name)))
        for name, default, lo, hi in (
            ("silero_semitones", 0.3, -4.0, 4.0), ("voice_speed", 1.0, 0.7, 1.4),
        ):
            try:
                value = float(getattr(self, name))
                if not math.isfinite(value):
                    value = default
            except (TypeError, ValueError):
                value = default
            setattr(self, name, max(lo, min(hi, value)))
        self.silero_speaker = str(self.silero_speaker or "kseniya")
        if self.speak_language not in ("ru", "en", "zh", "ja", "ko", "de"):
            self.speak_language = "ru"
        if self.foreign_voice not in ("F1", "F2", "F3", "F4", "F5"):
            self.foreign_voice = "F2"
        try:
            self.accent_level = max(0, min(2, int(self.accent_level)))
        except (TypeError, ValueError):
            self.accent_level = 1
        self.smart_model = str(self.smart_model or "").strip()
        # Мия 3.6: инициатива — мягкие пределы, без жёсткого малого лимита.
        try:
            chance = float(self.initiative_chance)
        except (TypeError, ValueError):
            chance = 0.55
        self.initiative_chance = max(0.0, min(1.0, chance))
        for name, default, lo, hi in (
            ("initiative_cooldown_minutes", 2.0, 0.0, 240.0),
            ("initiative_first_delay_seconds", 55.0, 0.0, 3600.0),
            ("initiative_poll_seconds", 30.0, 5.0, 3600.0),
            ("initiative_after_user_silence_seconds", 20.0, 0.0, 3600.0),
        ):
            try:
                value = float(getattr(self, name))
            except (TypeError, ValueError):
                value = default
            setattr(self, name, max(lo, min(hi, value)))
        try:
            init_per_day = int(self.initiative_max_per_day)
        except (TypeError, ValueError):
            init_per_day = 0
        self.initiative_max_per_day = max(0, min(10000, init_per_day))

    # ---- persistence -----------------------------------------------------
    @classmethod
    def load(cls) -> "Config":
        if CONFIG_PATH.exists():
            try:
                raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            except Exception:
                raw = {}
            if not isinstance(raw, dict):
                raw = {}
            if int(raw.get("version", 1) or 1) < CONFIG_VERSION:
                raw = cls._migrate(raw)
            # Мия 3.5: старые дефолты 3.4 (25 мин / 10 в день) были ограничением,
            # которое пользователь просил снять. Если в конфиге ещё нет новых
            # quips-полей и стоят ровно прежние дефолты — переводим на новый темп
            # (4 мин / без дневного лимита). Явные нестандартные значения не трогаем.
            if (
                not bool(raw.get("humor_pace_migrated", False))
                and raw.get("humor_spontaneous_min_minutes") == 25.0
                and raw.get("humor_spontaneous_max_per_day") == 10
            ):
                raw["humor_spontaneous_min_minutes"] = 4.0
                raw["humor_spontaneous_max_per_day"] = 0
            raw["humor_pace_migrated"] = True
            # Мия 3.7 (один раз): старое имя модели DeepSeek снято с поддержки,
            # а память диалога в 8 реплик была коротковата для живого разговора.
            if not bool(raw.get("mind_migrated", False)):
                if raw.get("model") == "deepseek-chat":
                    raw["model"] = "deepseek-flash"
                if raw.get("history_turns") == 8:
                    raw["history_turns"] = 14
            raw["mind_migrated"] = True
            # Мия 3.7.1 (один раз): более мелодичный голос вместо прежнего по умолчанию.
            if not bool(raw.get("accent_migrated", False)):
                if raw.get("silero_speaker") == "xenia":
                    raw["silero_speaker"] = "kseniya"
            raw["accent_migrated"] = True
            # Мия 3.7.2 (один раз): почти без сдвига тона, чтобы тембр был родным.
            if not bool(raw.get("clean_voice_migrated", False)):
                if raw.get("silero_semitones") in (0.8, 1.2):
                    raw["silero_semitones"] = 0.3
            raw["clean_voice_migrated"] = True
            known = {f for f in cls.__dataclass_fields__}
            cfg = cls(**{k: v for k, v in raw.items() if k in known})
            cfg.save()
            return cfg
        cfg = cls()
        cfg.save()
        return cfg

    @classmethod
    def _migrate(cls, raw: dict) -> dict:
        """Migrate older configs, preserving every value the user already set."""
        defaults = cls()
        try:
            old_version = int(raw.get("version", 1) or 1)
        except (TypeError, ValueError):
            old_version = 1
        if old_version < 2:
            # v1 -> v2: the mascot was renamed and gained voice/volume/zoom settings.
            if raw.get("name") in (None, "", "DeepSeek"):
                raw["name"] = defaults.name
            wake = raw.get("wake_words") or []
            if not isinstance(wake, list) or "мия" not in wake:
                raw["wake_words"] = defaults.wake_words
            for key in ("voice", "tts_engine", "volume", "voice_enabled", "wander_enabled",
                        "hotkey_voice", "hotkey_volume_up", "hotkey_volume_down",
                        "hotkey_scale_up", "hotkey_scale_down"):
                if raw.get(key) in (None, ""):
                    raw[key] = getattr(defaults, key)
        if old_version < 3:
            # v2 -> v3: direct desktop/chat control, persistent dialog, deeper agent loop.
            for key in ("desktop_enabled", "chat_enabled", "persist_dialog"):
                if raw.get(key) is None:
                    raw[key] = getattr(defaults, key)
            if not isinstance(raw.get("chat_profiles"), dict):
                raw["chat_profiles"] = {}
            try:
                # Старый дефолт v2 был 6. Явно увеличенное пользователем значение
                # сохраняем, а дефолт поднимаем до нового (30 шагов на ход).
                steps = int(raw.get("max_tool_steps", 6) or 0)
            except (TypeError, ValueError):
                steps = 6
            if steps <= 6:
                steps = defaults.max_tool_steps
            raw["max_tool_steps"] = max(1, steps)
        if old_version < 4:
            # v3 -> v4 (Мия 3.0): самообучение и собственный композитор.
            for key in ("self_learning_enabled", "music_enabled", "self_learning_max_per_turn"):
                if raw.get(key) is None:
                    raw[key] = getattr(defaults, key)
        raw["version"] = CONFIG_VERSION
        return raw

    def save(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_PATH)

    # -- dict-style compatibility (other modules expect cfg.get("llm")) -----
    def get(self, key: str, default=None):
        sections = {
            "llm": {
                "enabled": True,
                "base_url": "https://api.deepseek.com",
                "model": self.model,
                "temperature": self.temperature,
                "max_tokens": 700,
                "timeout_seconds": 60,
                "system_prompt": "",
            },
            "vision": {
                "enabled": self.vision_enabled,
                "model": self.vision_model,
                "max_width": self.vision_max_width,
                "jpeg_quality": self.vision_jpeg_quality,
                "base_url": "https://api.deepseek.com",
            },
            "desktop": {"enabled": self.desktop_enabled},
            "chat": {
                "enabled": self.chat_enabled,
                "hotkey": "ctrl+alt+c",
                "profiles": self.chat_profiles,
            },
            "autoreply": {
                "enabled": self.chat_autoreply_enabled,
                "user_enabled": self.autoreply_user_enabled,
                "general_knowledge": self.autoreply_general_knowledge,
                "interval": self.autoreply_interval,
                "max_per_minute": self.autoreply_max_per_minute,
            },
            "agent": {
                "max_steps": self.max_tool_steps,
                "persist_dialog": self.persist_dialog,
            },
            "learning": {
                "enabled": self.self_learning_enabled,
                "max_per_turn": self.self_learning_max_per_turn,
                "path": str(LESSONS_PATH),
            },
            "music": {
                "enabled": self.music_enabled,
                "dir": str(MUSIC_DIR),
            },
            "notes": {
                "enabled": self.notes_enabled,
                "path": str(NOTES_PATH),
            },
            "weather": {
                "enabled": self.weather_enabled,
                "city": self.city,
            },
            "translate": {"enabled": self.translate_enabled},
            "diary": {"enabled": self.diary_enabled},
            "humor": {
                "enabled": self.humor_enabled,
                "adult": self.humor_adult,
                "dark": self.humor_dark,
                "spontaneous_enabled": self.humor_spontaneous_enabled,
                "spontaneous_min_minutes": self.humor_spontaneous_min_minutes,
                "spontaneous_max_per_day": self.humor_spontaneous_max_per_day,
                "quips_enabled": self.humor_quips_enabled,
                "quip_cooldown_minutes": self.humor_quip_cooldown_minutes,
                "quips_max_per_day": self.humor_quips_max_per_day,
            },
            "dialog_memory": {"enabled": self.dialog_memory_enabled},
            "break_coach": {
                "enabled": self.break_reminders_enabled,
                "after_minutes": self.break_after_minutes,
                "cooldown_minutes": self.break_cooldown_minutes,
                "idle_reset_seconds": self.break_idle_reset_seconds,
                "max_per_day": self.break_max_per_day,
            },
            "initiative": {
                "enabled": self.initiative_enabled,
                "chance": self.initiative_chance,
                "cooldown_minutes": self.initiative_cooldown_minutes,
                "first_delay_seconds": self.initiative_first_delay_seconds,
                "poll_seconds": self.initiative_poll_seconds,
                "after_user_silence_seconds": self.initiative_after_user_silence_seconds,
                "max_per_day": self.initiative_max_per_day,
            },
            "fast_voice": {
                "enabled": self.fast_voice_enabled,
                "history_turns": 2,
            },
            "voice": {
                "voice": self.voice,
                "rate": self.rate,
                "full_answers": self.voice_full_answers,
                "emotion_enabled": self.voice_emotion_enabled,
                "emotion_strength": self.voice_emotion_strength,
            },
            "stt": {
                "model": self.stt_model,
                "language": "ru",
                "streaming": self.stt_streaming,
                "partial_interval_ms": self.stt_partial_interval_ms,
                "fast_silence_ms": self.stt_fast_silence_ms,
            },
        }
        if key in sections:
            return sections[key]
        return getattr(self, key, default)

    def __getitem__(self, key: str):
        value = self.get(key, None)
        if value is None:
            raise KeyError(key)
        return value

    def as_dict(self) -> dict:
        data = asdict(self)
        data.setdefault("llm", self.get("llm"))
        data.setdefault("chat", self.get("chat"))
        return data


def api_key(cfg=None) -> str:
    """DeepSeek key: env var first, then the DSH credential store, then config file.

    Accepts an optional config argument for compatibility with callers that pass
    the whole config object around.
    """
    env = os.environ.get("DEEPSEEK_API_KEY")
    if env:
        return env.strip()
    cred = Path(os.path.expanduser("~")) / ".dsh" / ".credentials.yaml"
    if cred.exists():
        try:
            for line in cred.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line.startswith("DEEPSEEK_API_KEY:"):
                    return line.split(":", 1)[1].strip().strip("'\"")
        except Exception:
            pass
    local = CONFIG_DIR / "secret.json"
    if local.exists():
        try:
            return json.loads(local.read_text(encoding="utf-8")).get("deepseek_api_key", "")
        except Exception:
            return ""
    return ""
