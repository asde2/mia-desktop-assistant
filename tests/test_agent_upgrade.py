"""Upgrade tests for the smarter agent loop and fact memory (docs/UPGRADE_SPEC.md §3).

Uses only a scripted FakeLLM and a fake ``tools.call``: no network, no GUI, no
real config files are touched.
"""
from __future__ import annotations

import copy
import inspect
import json
import logging
import types

import pytest

from app.brain import agent as agent_mod
from app.brain import memory
from app.brain import tools as tools_mod
from app.brain.agent import Agent
from app.brain.llm import LLMError, ToolCall


# --------------------------------------------------------------------- fakes
class FakeLLM:
    """Scripted streaming LLM.

    ``steps`` is a list where each item is one LLM call's behaviour: a list of
    stream events (dicts, or exceptions raised mid-stream), an exception raised
    before iteration, or a callable returning such a list.
    """

    def __init__(self, steps):
        self.steps = list(steps)
        self.calls: list[dict] = []

    def stream(self, messages, tools=None):
        self.calls.append({"messages": copy.deepcopy(messages), "tools": tools})
        step = self.steps.pop(0) if self.steps else []
        if isinstance(step, BaseException):
            raise step
        if callable(step):
            step = step(messages, tools)
        if isinstance(step, BaseException):
            raise step
        for item in step:
            if isinstance(item, BaseException):
                raise item
            yield item


def text(*pieces: str) -> list[dict]:
    return [{"type": "text", "text": piece} for piece in pieces] + [
        {"type": "done", "text": "".join(pieces)}
    ]


def calls(*items: ToolCall) -> list[dict]:
    return [{"type": "tool_calls", "calls": list(items)}, {"type": "done", "text": ""}]


def tc(call_id: str, name: str, **parsed) -> ToolCall:
    return ToolCall(
        id=call_id,
        name=name,
        arguments=json.dumps(parsed, ensure_ascii=False),
        parsed=dict(parsed),
    )


def kinds(events) -> list[str]:
    return [event[0] for event in events]


def final_of(events) -> str:
    finals = [event for event in events if event[0] == "final"]
    assert len(finals) == 1, events
    return finals[0][1]


@pytest.fixture()
def tool_spy(monkeypatch):
    log: list[tuple[str, dict]] = []
    results: dict[str, object] = {}

    def fake_call(name: str, args: dict) -> str:
        log.append((name, copy.deepcopy(args)))
        value = results.get(name, f"результат {name}")
        if callable(value):
            return value(name, args)  # type: ignore[operator]
        return value  # type: ignore[return-value]

    monkeypatch.setattr(tools_mod, "call", fake_call)
    return types.SimpleNamespace(calls=log, results=results)


# ------------------------------------------------------------ signature / API
def test_signature_is_backwards_compatible(tmp_path) -> None:
    params = inspect.signature(Agent.__init__).parameters
    assert list(params)[:5] == ["self", "llm", "name", "max_steps", "history_turns"]
    assert params["max_steps"].default == 6
    assert params["history_turns"].default == 8
    assert params["history_path"].default is None
    assert params["memory_path"].default is None

    llm = FakeLLM([text("Привет")])
    agent = Agent(llm, "Мия")
    assert (agent.max_steps, agent.history_turns) == (6, 8)
    assert agent.history_path is None and agent.memory_path is None

    # the exact call pipeline makes: four positional arguments
    llm2 = FakeLLM([text("ок")])
    agent2 = Agent(llm2, "Мия", 6, 8)
    assert final_of(list(agent2.ask("эй"))) == "ок"

    # positional legacy call plus keyword-only persistence
    llm3 = FakeLLM([text("ок")])
    agent3 = Agent(llm3, "Мия", 6, 8, history_path=tmp_path / "h.jsonl")
    assert agent3.history_path == tmp_path / "h.jsonl"
    assert final_of(list(agent3.ask("эй"))) == "ок"


def test_events_and_prompt_layout(tool_spy, tmp_path) -> None:
    llm = FakeLLM([text("При", "вет!")])
    agent = Agent(
        llm, "Мия", history_path=tmp_path / "h.jsonl", memory_path=tmp_path / "m.json"
    )
    events = list(agent.ask("  привет  "))
    assert kinds(events) == ["text", "text", "final"]
    assert all(len(event) == 2 for event in events)
    assert final_of(events) == "Привет!"
    assert len(llm.calls) == 1
    assert llm.calls[0]["tools"] == tools_mod.TOOL_SPECS
    messages = llm.calls[0]["messages"]
    assert messages[0]["role"] == "system" and "Мия" in messages[0]["content"]
    assert messages[-1] == {"role": "user", "content": "привет"}
    assert agent.history == [
        {"role": "user", "content": "привет"},
        {"role": "assistant", "content": "Привет!"},
    ]


def test_empty_user_text_does_nothing(tool_spy, tmp_path) -> None:
    llm = FakeLLM([text("не должно вызваться")])
    agent = Agent(
        llm, "Мия", history_path=tmp_path / "h.jsonl", memory_path=tmp_path / "m.json"
    )
    assert list(agent.ask("   \n ")) == []
    assert llm.calls == []
    assert agent.history == []
    assert not (tmp_path / "h.jsonl").exists()


# ------------------------------------------------------------------- tool dedup
def test_identical_tool_calls_executed_once_per_request(tool_spy, tmp_path) -> None:
    tool_spy.results["clipboard_set"] = "скопировано"
    # same name + same args -> cached; different args -> executed
    llm = FakeLLM(
        [
            calls(
                tc("c1", "clipboard_set", text="секрет"),
                tc("c2", "clipboard_set", text="секрет"),
                tc("c3", "clipboard_set", text="другое"),
            ),
            text("Всё сделала."),
        ]
    )
    agent = Agent(
        llm, "Мия", history_path=tmp_path / "h.jsonl", memory_path=tmp_path / "m.json"
    )
    events = list(agent.ask("скопируй"))

    assert tool_spy.calls == [
        ("clipboard_set", {"text": "секрет"}),
        ("clipboard_set", {"text": "другое"}),
    ]
    tool_events = [event for event in events if event[0] == "tool"]
    assert len(tool_events) == 6  # two events per call, including cached repeats
    assert all(len(event) == 4 for event in tool_events)
    assert [event[3] for event in tool_events if event[3]] == [
        "скопировано",
        "скопировано",
        "скопировано",
    ]
    assert final_of(events) == "Всё сделала."

    # Every tool_call id must get a matching tool message in the next request.
    second_messages = llm.calls[1]["messages"]
    tool_messages = [m for m in second_messages if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_messages] == ["c1", "c2", "c3"]
    assert [m["content"] for m in tool_messages] == [
        "скопировано",
        "скопировано",
        "скопировано",
    ]


def test_dedup_normalises_argument_key_order(tool_spy, tmp_path) -> None:
    first = ToolCall(
        id="k1",
        name="read_file",
        arguments='{"path": "a.txt", "encoding": "utf-8"}',
        parsed={"path": "a.txt", "encoding": "utf-8"},
    )
    second = ToolCall(
        id="k2",
        name="read_file",
        arguments='{"encoding":"utf-8","path":"a.txt"}',
        parsed={"encoding": "utf-8", "path": "a.txt"},
    )
    llm = FakeLLM([calls(first, second), text("Готово")])
    agent = Agent(
        llm, "Мия", history_path=tmp_path / "h.jsonl", memory_path=tmp_path / "m.json"
    )
    assert final_of(list(agent.ask("прочти"))) == "Готово"
    assert tool_spy.calls == [("read_file", {"path": "a.txt", "encoding": "utf-8"})]


def test_dedup_across_steps_and_cache_is_reset_between_requests(tool_spy, tmp_path) -> None:
    tool_spy.results["read_file"] = "содержимое"
    llm = FakeLLM(
        [
            calls(tc("a1", "read_file", path="a.txt")),
            calls(tc("a2", "read_file", path="a.txt")),
            text("Готово"),
            calls(tc("b1", "read_file", path="a.txt")),
            text("Ещё раз"),
        ]
    )
    agent = Agent(
        llm,
        "Мия",
        max_steps=3,
        history_path=tmp_path / "h.jsonl",
        memory_path=tmp_path / "m.json",
    )
    assert final_of(list(agent.ask("прочти"))) == "Готово"
    assert len(tool_spy.calls) == 1
    # The second LLM request in the same ask saw both tool result messages.
    tool_msgs = [m for m in llm.calls[2]["messages"] if m.get("role") == "tool"]
    assert [m["content"] for m in tool_msgs] == ["содержимое", "содержимое"]

    # A new request may execute the same tool call again.
    assert final_of(list(agent.ask("прочти снова"))) == "Ещё раз"
    assert len(tool_spy.calls) == 2


# ----------------------------------------------------------------- LLM retries
@pytest.mark.parametrize(
    "message",
    [
        "нет связи с DeepSeek: HTTPSConnectionPool(port=443): Read timed out",
        "ошибка сервера 500: внутренняя ошибка",
        "ошибка сервера 502: Bad Gateway",
        "ошибка сервера 503: Service Unavailable",
        "ошибка сервера 504: Gateway Timeout",
        "временный сбой сети",
        "network timeout",
        "ConnectionResetError: connection reset by peer",
    ],
)
def test_transient_error_is_retried_once(tool_spy, tmp_path, message) -> None:
    llm = FakeLLM([LLMError(message), text("Ответила")])
    hpath = tmp_path / "h.jsonl"
    agent = Agent(llm, "Мия", history_path=hpath, memory_path=tmp_path / "m.json")
    events = list(agent.ask("привет"))
    assert len(llm.calls) == 2
    assert "error" not in kinds(events)
    assert final_of(events) == "Ответила"
    assert [m["content"] for m in agent.history] == ["привет", "Ответила"]
    saved = [json.loads(line) for line in hpath.read_text(encoding="utf-8").splitlines()]
    assert saved == [
        {"role": "user", "content": "привет"},
        {"role": "assistant", "content": "Ответила"},
    ]


@pytest.mark.parametrize(
    "message",
    [
        "нет ключа API",
        "ключ API отклонён",
        "закончились средства на балансе DeepSeek",
        "слишком много запросов, притормози",
        "ошибка сервера 400: bad request",
        "ошибка сервера 401: unauthorized",
        "ошибка сервера 402: payment required",
        "ошибка сервера 429: too many requests",
        "совсем непонятная ошибка",
    ],
)
def test_non_retryable_error_is_not_retried_nor_saved(tool_spy, tmp_path, message) -> None:
    llm = FakeLLM([LLMError(message), text("Не должно дойти")])
    hpath = tmp_path / "h.jsonl"
    agent = Agent(llm, "Мия", history_path=hpath, memory_path=tmp_path / "m.json")
    events = list(agent.ask("привет"))
    assert len(llm.calls) == 1
    assert kinds(events) == ["error"]
    assert events[0][1] == message
    assert agent.history == []
    assert not hpath.exists()


def test_transient_error_is_retried_only_once(tool_spy, tmp_path) -> None:
    llm = FakeLLM(
        [
            LLMError("нет связи с DeepSeek: timeout"),
            LLMError("нет связи с DeepSeek: timeout"),
            text("лишний ответ"),
        ]
    )
    hpath = tmp_path / "h.jsonl"
    agent = Agent(llm, "Мия", history_path=hpath, memory_path=tmp_path / "m.json")
    events = list(agent.ask("привет"))
    assert len(llm.calls) == 2
    assert kinds(events) == ["error"]
    assert "нет связи" in events[0][1]
    assert agent.history == []
    assert not hpath.exists()


@pytest.mark.parametrize(
    "first_step",
    [
        [{"type": "text", "text": "Начала отвечать"}, LLMError("нет связи с DeepSeek: timeout")],
        [
            {"type": "tool_calls", "calls": [tc("x1", "system_info")]},
            LLMError("нет связи с DeepSeek: timeout"),
        ],
    ],
)
def test_no_retry_after_partial_output(tool_spy, tmp_path, first_step) -> None:
    llm = FakeLLM([first_step, text("Не должно дойти")])
    hpath = tmp_path / "h.jsonl"
    agent = Agent(llm, "Мия", history_path=hpath, memory_path=tmp_path / "m.json")
    events = list(agent.ask("привет"))
    assert len(llm.calls) == 1
    assert tool_spy.calls == []
    assert "error" in kinds(events)
    assert "final" not in kinds(events)
    assert agent.history == []
    assert not hpath.exists()


# ---------------------------------------------------------------- step budget
def test_max_steps_forces_final_call_without_tools(tool_spy, tmp_path) -> None:
    tool_spy.results["read_file"] = "данные"
    llm = FakeLLM(
        [
            calls(tc("s1", "read_file", path="a.txt")),
            calls(tc("s2", "read_file", path="b.txt")),
            text("Итог: ", "прочитала оба файла."),
        ]
    )
    hpath = tmp_path / "h.jsonl"
    agent = Agent(
        llm,
        "Мия",
        max_steps=2,
        history_path=hpath,
        memory_path=tmp_path / "m.json",
    )
    events = list(agent.ask("прочти два файла"))

    assert len(llm.calls) == 3
    assert llm.calls[0]["tools"] == tools_mod.TOOL_SPECS
    assert llm.calls[1]["tools"] == tools_mod.TOOL_SPECS
    assert llm.calls[2]["tools"] is None  # final call has no tools at all
    assert [c[0] for c in tool_spy.calls] == ["read_file", "read_file"]

    final_request = llm.calls[2]["messages"]
    tool_messages = [m for m in final_request if m.get("role") == "tool"]
    assert [m["content"] for m in tool_messages] == ["данные", "данные"]
    # the extra call is told to wrap up
    assert final_request[-1]["role"] == "system"

    assert final_of(events) == "Итог: прочитала оба файла."
    assert [m["content"] for m in agent.history] == [
        "прочти два файла",
        "Итог: прочитала оба файла.",
    ]


def test_system_prompt_tells_agent_its_tool_budget(tool_spy, tmp_path) -> None:
    llm = FakeLLM([text("Готово.")])
    agent = Agent(
        llm,
        "Мия",
        max_steps=30,
        history_path=tmp_path / "h.jsonl",
        memory_path=tmp_path / "m.json",
    )
    list(agent.ask("привет"))
    system = llm.calls[0]["messages"][0]["content"]
    assert "Бюджет инструментов" in system
    assert "30 раундов" in system
    assert "несколько вызовов в одном раунде считаются одним шагом" in system


def test_remaining_tool_budget_is_reported_after_each_tool_round(tool_spy, tmp_path) -> None:
    tool_spy.results["read_file"] = "данные"
    llm = FakeLLM([
        calls(tc("s1", "read_file", path="a.txt")),
        text("Готово."),
    ])
    agent = Agent(
        llm,
        "Мия",
        max_steps=3,
        history_path=tmp_path / "h.jsonl",
        memory_path=tmp_path / "m.json",
    )
    list(agent.ask("прочитай файл"))
    second_messages = llm.calls[1]["messages"]
    notes = [
        m["content"]
        for m in second_messages
        if m.get("role") == "system" and "Осталось раундов с инструментами" in str(m.get("content"))
    ]
    assert notes and "2 из 3" in notes[-1]
    assert [m["content"] for m in second_messages if m.get("role") == "tool"] == ["данные"]


@pytest.mark.parametrize(
    "final_step",
    [
        [],
        [{"type": "done", "text": ""}],
        [{"type": "text", "text": "   \n "}],
        [{"type": "tool_calls", "calls": [tc("z9", "read_file", path="c.txt")]}],
    ],
)
def test_honest_fallback_when_final_call_gives_no_text(tool_spy, tmp_path, final_step) -> None:
    llm = FakeLLM([calls(tc("s1", "system_info")), final_step])
    hpath = tmp_path / "h.jsonl"
    agent = Agent(
        llm,
        "Мия",
        max_steps=1,
        history_path=hpath,
        memory_path=tmp_path / "m.json",
    )
    events = list(agent.ask("сделай сложное"))

    assert len(llm.calls) == 2
    assert llm.calls[1]["tools"] is None
    final = final_of(events)
    assert final.strip()
    assert "Сделала, но нечего добавить" not in final
    assert any(
        word in final.lower()
        for word in ("не успела", "не заверш", "недоделан", "не всё", "не все")
    )
    # tool calls invented by the final answer are never executed
    assert [c[0] for c in tool_spy.calls] == ["system_info"]
    assert [m["content"] for m in agent.history] == ["сделай сложное", final]
    saved = [json.loads(line)["content"] for line in hpath.read_text(encoding="utf-8").splitlines()]
    assert saved == ["сделай сложное", final]


def test_zero_max_steps_still_uses_one_call_without_tools(tool_spy, tmp_path) -> None:
    llm = FakeLLM([text("Без инструментов")])
    agent = Agent(
        llm,
        "Мия",
        max_steps=0,
        history_path=tmp_path / "h.jsonl",
        memory_path=tmp_path / "m.json",
    )
    events = list(agent.ask("привет"))
    assert len(llm.calls) == 1
    assert llm.calls[0]["tools"] is None
    assert final_of(events) == "Без инструментов"


# --------------------------------------------------------------- history file
def test_history_persisted_trimmed_and_reset(tool_spy, tmp_path) -> None:
    hpath = tmp_path / "history.jsonl"
    llm = FakeLLM([text("Ответ 1"), text("Ответ 2"), text("Ответ 3")])
    agent = Agent(
        llm,
        "Мия",
        history_turns=2,
        history_path=hpath,
        memory_path=tmp_path / "m.json",
    )
    for question in ("Вопрос 1", "Вопрос 2", "Вопрос 3"):
        assert final_of(list(agent.ask(question))).startswith("Ответ")

    # only the last two pairs are kept, both in memory and on disk
    assert [m["content"] for m in agent.history] == [
        "Вопрос 2",
        "Ответ 2",
        "Вопрос 3",
        "Ответ 3",
    ]
    saved = [json.loads(line) for line in hpath.read_text(encoding="utf-8").splitlines()]
    assert saved == agent.history

    # A fresh agent restores the window; the next request sees it in the prompt.
    llm2 = FakeLLM([text("Ответ 4")])
    agent2 = Agent(
        llm2,
        "Мия",
        history_turns=2,
        history_path=hpath,
        memory_path=tmp_path / "m.json",
    )
    assert agent2.history == agent.history
    assert final_of(list(agent2.ask("Вопрос 4"))) == "Ответ 4"
    sent = llm2.calls[0]["messages"]
    assert [(m["role"], m["content"]) for m in sent[1:-1]] == [
        ("user", "Вопрос 2"),
        ("assistant", "Ответ 2"),
        ("user", "Вопрос 3"),
        ("assistant", "Ответ 3"),
    ]
    assert sent[-1] == {"role": "user", "content": "Вопрос 4"}

    # reset() forgets the dialogue and clears the saved file
    agent2.reset()
    assert agent2.history == []
    assert hpath.read_text(encoding="utf-8").strip() == ""

    llm3 = FakeLLM([text("Чистый старт")])
    agent3 = Agent(
        llm3,
        "Мия",
        history_turns=2,
        history_path=hpath,
        memory_path=tmp_path / "m.json",
    )
    assert agent3.history == []
    list(agent3.ask("Вопрос 5"))
    assert [m["role"] for m in llm3.calls[0]["messages"]] == ["system", "user"]


def test_history_loader_tolerates_garbage_and_legacy_json(tool_spy, tmp_path) -> None:
    hpath = tmp_path / "h.jsonl"
    hpath.write_text(
        "not json\n"
        + json.dumps({"role": "user", "content": "Привет"}, ensure_ascii=False)
        + "\n"
        + json.dumps({"role": "assistant", "content": "Здравствуй"}, ensure_ascii=False)
        + "\n"
        + json.dumps({"role": "assistant", "content": "сирота"}, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    agent = Agent(
        FakeLLM([text("ок")]),
        "Мия",
        history_turns=4,
        history_path=hpath,
        memory_path=tmp_path / "m.json",
    )
    assert agent.history == [
        {"role": "user", "content": "Привет"},
        {"role": "assistant", "content": "Здравствуй"},
    ]

    # a whole-file JSON array is accepted as well
    p2 = tmp_path / "h2.jsonl"
    p2.write_text(
        json.dumps(
            [{"role": "user", "content": "u"}, {"role": "assistant", "content": "a"}],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    agent2 = Agent(
        FakeLLM([]),
        "Мия",
        history_turns=4,
        history_path=p2,
        memory_path=tmp_path / "m.json",
    )
    assert [m["content"] for m in agent2.history] == ["u", "a"]


def test_llm_error_never_touches_existing_history(tool_spy, tmp_path) -> None:
    hpath = tmp_path / "h.jsonl"
    first = Agent(
        FakeLLM([text("Первый ответ")]),
        "Мия",
        history_path=hpath,
        memory_path=tmp_path / "m.json",
    )
    list(first.ask("Первый вопрос"))
    before = hpath.read_text(encoding="utf-8")

    second = Agent(
        FakeLLM([LLMError("ключ API отклонён")]),
        "Мия",
        history_path=hpath,
        memory_path=tmp_path / "m.json",
    )
    events = list(second.ask("Второй вопрос"))
    assert kinds(events) == ["error"]
    assert [m["content"] for m in second.history] == ["Первый вопрос", "Первый ответ"]
    assert hpath.read_text(encoding="utf-8") == before

    # an error after a successful tool call is not saved either
    third = Agent(
        FakeLLM(
            [
                calls(tc("e1", "system_info")),
                LLMError("слишком много запросов, притормози"),
            ]
        ),
        "Мия",
        history_path=hpath,
        memory_path=tmp_path / "m.json",
    )
    events3 = list(third.ask("Третий вопрос"))
    assert "error" in kinds(events3) and "final" not in kinds(events3)
    assert hpath.read_text(encoding="utf-8") == before


def test_no_history_or_memory_files_created_by_default(tool_spy, tmp_path, monkeypatch) -> None:
    mpath = tmp_path / "memory.json"
    legacy_memory = tmp_path / "legacy_memory.json"
    monkeypatch.setattr(memory, "MEMORY_PATH", mpath)
    # the old module attribute is still honoured as a memory path, not history
    monkeypatch.setattr(agent_mod, "MEMORY_PATH", legacy_memory)
    llm = FakeLLM([text("Привет")])
    agent = Agent(llm, "Мия")
    assert agent.history_path is None and agent.memory_path is None
    events = list(agent.ask("привет"))
    assert final_of(events) == "Привет"
    assert agent.history == [
        {"role": "user", "content": "привет"},
        {"role": "assistant", "content": "Привет"},
    ]
    assert not mpath.exists()
    assert not legacy_memory.exists()


# ---------------------------------------------------------- relevant memory
def test_relevant_and_fresh_facts_in_system_prompt(tool_spy, tmp_path) -> None:
    mpath = tmp_path / "memory.json"
    memory.remember_fact("собака", "Бим", path=mpath, ts=1000.0)
    for i in range(15):
        memory.remember_fact(f"тема{i}", f"свежий факт {i}", path=mpath, ts=2000.0 + i)

    llm = FakeLLM([text("Бим.")])
    agent = Agent(
        llm,
        "Мия",
        history_path=tmp_path / "h.jsonl",
        memory_path=mpath,
    )
    list(agent.ask("Как зовут мою собаку?"))
    system = llm.calls[0]["messages"][0]["content"]

    assert "собака: Бим" in system  # old but relevant fact
    assert "тема14: свежий факт 14" in system  # fresh facts are still there
    assert "тема0:" not in system  # it is not "the last ten" any more
    # only the system prompt carries memory
    assert all("собака: Бим" not in str(m.get("content", "")) for m in llm.calls[0]["messages"][1:])


def test_agent_memory_path_override(tool_spy, tmp_path) -> None:
    mpath = tmp_path / "custom" / "memory.json"
    memory.remember_fact("кошка", "Мурка", path=mpath)
    llm = FakeLLM([text("Мурка.")])
    agent = Agent(
        llm,
        "Мия",
        history_path=tmp_path / "h.jsonl",
        memory_path=mpath,
    )
    list(agent.ask("Как зовут кошку?"))
    assert "кошка: Мурка" in llm.calls[0]["messages"][0]["content"]


# -------------------------------------------------------------- safe logging
def test_logs_never_contain_tool_arguments_or_results(tool_spy, tmp_path, caplog) -> None:
    secret_message = "очень-секретный-текст-123"
    secret_clipboard = "пароль-из-буфера-456"
    tool_spy.results["chat"] = secret_message
    tool_spy.results["clipboard"] = secret_clipboard
    llm = FakeLLM(
        [
            calls(
                tc("p1", "chat", service="telegram", message=secret_message),
                tc("p2", "clipboard", action="get"),
            ),
            text("Отправила."),
        ]
    )
    agent = Agent(
        llm,
        "Мия",
        history_path=tmp_path / "h.jsonl",
        memory_path=tmp_path / "m.json",
    )
    with caplog.at_level(logging.DEBUG, logger="agent"):
        events = list(agent.ask("отправь " + secret_message))
    assert final_of(events) == "Отправила."
    logged = caplog.text
    assert "chat" in logged and "clipboard" in logged
    assert secret_message not in logged
    assert secret_clipboard not in logged
    # the UI events still carry the real args/results, untouched
    tool_events = [event for event in events if event[0] == "tool"]
    assert [event[3] for event in tool_events if event[3]] == [secret_message, secret_clipboard]
    assert tool_events[0][2] == {"service": "telegram", "message": secret_message}


# -------------------------------------------------------------------- memory
def test_memory_roundtrip_and_existing_format(tmp_path) -> None:
    path = tmp_path / "memory.json"
    entry = memory.remember_fact("собака", "Бим", path=path, ts=123.0)
    assert entry == {"key": "собака", "value": "Бим", "ts": 123.0}
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"facts": [{"key": "собака", "value": "Бим", "ts": 123.0}]}
    assert memory.load_facts(path) == data["facts"]
    assert memory.recall_facts("собака", path=path) == data["facts"]
    assert memory.memory_text("собака", path=path) == "собака: Бим"
    assert memory.load_memory(path) == data


def test_remember_fact_replaces_same_key_and_caps_count(tmp_path) -> None:
    path = tmp_path / "memory.json"
    memory.remember_fact("Собака", "Бим", path=path, ts=1)
    memory.remember_fact("работа", "дизайнер", path=path, ts=2)
    memory.remember_fact("собака", "Лайка", path=path, ts=3)
    facts = memory.load_facts(path)
    assert [(f["key"], f["value"]) for f in facts] == [
        ("работа", "дизайнер"),
        ("собака", "Лайка"),
    ]
    assert facts[-1]["ts"] == 3.0

    for i in range(70):
        memory.remember_fact(f"k{i}", f"v{i}", path=path, ts=float(i))
    facts = memory.load_facts(path)
    assert len(facts) == memory.MAX_FACTS == 60
    assert facts[0]["key"] == "k10" and facts[-1]["key"] == "k69"

    with pytest.raises(ValueError):
        memory.remember_fact("   ", "x", path=path)


def test_recall_ranks_russian_stem_matches_first(tmp_path) -> None:
    path = tmp_path / "memory.json"
    memory.remember_fact("работа", "программист", path=path, ts=1)
    memory.remember_fact("собака", "Бим", path=path, ts=2)
    memory.remember_fact("любимый напиток", "чай", path=path, ts=3)
    memory.remember_fact("город", "Москва", path=path, ts=4)

    assert memory.recall_facts("расскажи про мою собаку", path=path)[0]["key"] == "собака"
    assert memory.recall_facts("собакой", path=path)[0]["key"] == "собака"
    assert memory.recall_facts("Кем я работаю?", path=path)[0]["key"] == "работа"
    assert (
        memory.recall_facts("какой у меня любимый напиток", path=path)[0]["key"]
        == "любимый напиток"
    )
    # when the query matches, only matching facts are returned
    assert [f["key"] for f in memory.recall_facts("собака", path=path)] == ["собака"]


def test_recall_falls_back_to_latest_without_matches(tmp_path) -> None:
    path = tmp_path / "memory.json"
    for i in range(15):
        memory.remember_fact(f"тема{i}", f"значение{i}", path=path, ts=float(i))
    latest = memory.recall_facts("совершенно посторонний запрос", limit=3, path=path)
    assert [f["key"] for f in latest] == ["тема14", "тема13", "тема12"]
    assert memory.recall_facts("", limit=3, path=path) == latest
    text = memory.memory_text("совершенно посторонний запрос", limit=3, path=path)
    assert "тема14" in text and "тема13" in text and "тема12" in text
    assert "тема11" not in text
    assert memory.recall_facts("собака", limit=0, path=path) == []
    # strict mode for an explicit recall tool: a miss is an honest empty result
    assert memory.recall_facts("собака", path=path, fallback=False) == []
    assert memory.recall_facts("", limit=2, path=path, fallback=False) == latest[:2]


def test_memory_text_relevant_first_then_fresh(tmp_path) -> None:
    path = tmp_path / "memory.json"
    memory.remember_fact("собака", "Бим", path=path, ts=1.0)
    for i in range(12):
        memory.remember_fact(f"тема{i}", f"факт{i}", path=path, ts=10.0 + i)
    text = memory.memory_text("как зовут мою собаку", limit=4, path=path)
    assert text.split("; ") == [
        "собака: Бим",
        "тема11: факт11",
        "тема10: факт10",
        "тема9: факт9",
    ]


def test_memory_text_empty_and_default_value(tmp_path) -> None:
    path = tmp_path / "memory.json"
    assert memory.memory_text("что-нибудь", path=path) == ""
    assert memory.load_facts(path) == []
    assert memory.recall_facts("что-нибудь", path=path) == []
    memory.remember_fact("ключ", "", path=path)
    assert memory.memory_text("ключ", path=path) == "ключ: да"


def test_memory_load_tolerates_corrupt_and_partial_data(tmp_path) -> None:
    path = tmp_path / "memory.json"
    path.write_text("{не json", encoding="utf-8")
    assert memory.load_facts(path) == []
    assert memory.memory_text("", path=path) == ""
    # remember survives a corrupt file and rewrites a valid document
    memory.remember_fact("собака", "Бим", path=path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["facts"][0]["key"] == "собака" and saved["facts"][0]["value"] == "Бим"
    assert isinstance(saved["facts"][0]["ts"], float)

    path.write_text(
        json.dumps({"facts": [{"key": "a", "value": "b"}, "junk", {"value": "no key"}]}),
        encoding="utf-8",
    )
    assert memory.load_facts(path) == [{"key": "a", "value": "b", "ts": 0.0}]


def test_save_facts_is_atomic_and_cleans_temp_on_failure(tmp_path, monkeypatch) -> None:
    path = tmp_path / "memory.json"
    memory.remember_fact("собака", "Бим", path=path)
    original = path.read_text(encoding="utf-8")
    before = set(tmp_path.iterdir())

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(memory.os, "replace", boom)
    with pytest.raises(OSError):
        memory.remember_fact("собака", "Лайка", path=path)
    monkeypatch.undo()

    assert path.read_text(encoding="utf-8") == original
    assert set(tmp_path.iterdir()) == before  # temp file was removed


def test_memory_module_path_can_be_redirected(tmp_path, monkeypatch) -> None:
    custom = tmp_path / "mm.json"
    monkeypatch.setattr(memory, "MEMORY_PATH", custom)
    memory.remember_fact("собака", "Бим")
    assert custom.exists()
    assert memory.memory_text("собака") == "собака: Бим"


def test_memory_follows_config_path_when_module_path_untouched(tmp_path, monkeypatch) -> None:
    from app import config as config_mod

    custom = tmp_path / "cfg.json"
    monkeypatch.setattr(config_mod, "MEMORY_PATH", custom)
    memory.remember_fact("кот", "Барсик")
    assert custom.exists()
    assert memory.memory_text("кот") == "кот: Барсик"
