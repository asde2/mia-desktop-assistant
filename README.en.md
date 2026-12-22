# Mia: a voice-controlled whale girl on your desktop

[Русский](README.md) | **English** | [简体中文](README.zh-CN.md)

A voice assistant for Windows with a live 3D character. She responds to the name "Mia", answers out loud and helps with everyday tasks and your computer. She thinks through the DeepSeek API, while hearing and speaking run on your own machine.

> **Language note.** Mia's main language is Russian: the menus, built-in commands and her default voice are Russian. To talk to her in English, see [Other languages](#other-languages).

![Mia](docs/screenshot.png)

## What she can do

- **Talk:** a lively Russian voice with intonation and a light Chinese accent. She remembers your plans and keeps her own diary.
- **Languages:** conversation in English, Chinese, Japanese, Korean and German.
- **Custom commands:** teach her a routine once (for example "study": play rain sounds, focus for 40 minutes, put on glasses) and start it with one word. For now, teaching is done in Russian.
- **Study:** Chinese lessons, oral exams on a topic or your notes, role-play scenes in a foreign language with feedback on your mistakes, debates.
- **Computer:** apps, windows, volume, files, notes, reminders, weather, calculations.
- **Looks:** a wardrobe, colours for her hair, dress and eyes, dances, and a little whale that floats beside her.

![Colours](docs/colors.png)

## Installation

You need Windows 10 or 11, [Python 3.12](https://www.python.org/downloads/release/python-31210/) (the "Windows installer (64-bit)" file) and a [DeepSeek API](https://platform.deepseek.com) key.

1. Run `install.bat`. It downloads the libraries, a basic Russian voice and the speech recognition model.
   The installer also makes Mia start with Windows. You can turn this off in her tray menu ("Автозапуск с Windows").
2. Copy `config/secret.example.json` to `config/secret.json` and put your key in it. The `DEEPSEEK_API_KEY` environment variable works too.
3. Optional: run `install_voice.bat` for the livelier Russian voice (Silero).
4. Start her with `run.bat`.

## Other languages

Out of the box Mia speaks only Russian. To add English, Chinese, Japanese, Korean and German:

1. Finish the installation above and close Mia from her tray icon.
2. Run `install_languages.bat`. It downloads about 480 MB, so keep around 700 MB free. At the end it plays a sample of every language.
3. Start `run.bat` again and type one of these in her chat window:

| Language | Type in the chat |
|---|---|
| English | `speak English` |
| Chinese | `说中文` |
| Japanese | `日本語で話して` |
| Korean | `한국어로 말해 줘` |
| German | `sprich Deutsch` |
| Back to Russian | `speak Russian` |

You can also switch in the tray menu under "Язык" (Language). **Type the first switch instead of saying it:** until then she only recognises spoken Russian. After switching she understands both the chosen language and Russian by ear. She remembers the choice after a restart.

If a download fails, check that huggingface.co opens in your browser, then run `install_languages.bat` again.

## Privacy

Your key, her memory, the diary and the chat history are stored in the `config` folder, and logs in `logs`. Both are listed in `.gitignore`. Before publishing your own copy, make sure `config/secret.json` is not in it.

The text of your requests is sent to DeepSeek. Features that look at your screen send a screenshot there as well.

## Tests

```powershell
.venv\Scripts\python -m pytest -q tests
```

## Third-party work

- 3D model and viewer: [DeepSeek-chan 3D](https://banipest.github.io/deepseek-chan-3d/), MIT, licence text in `assets/chan3d_pet/LICENSE`.
- three.js: MIT, licence text in `assets/chan3d_pet/vendor/LICENSE`.
- Voices are not included in the repository; the installers download them: Silero, Piper and Supertonic 3 (the model is under OpenRAIL-M). Each has its own terms, so check them before any commercial use.

This is a hobby project and is not affiliated with DeepSeek.
