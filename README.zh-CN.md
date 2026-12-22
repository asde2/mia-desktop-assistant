# 米娅（Mia）：住在桌面上的鲸鱼娘语音助手

[Русский](README.md) | [English](README.en.md) | **简体中文**

一款带有 3D 角色的 Windows 语音助手。叫一声“米娅”，她就会开口回答，帮你处理日常事务、操作电脑。她通过 DeepSeek API 思考，语音识别和语音合成则在你自己的电脑上运行。

> **语言说明：** 米娅的主要语言是俄语，菜单、内置命令和默认语音都是俄语。想用中文和她聊天，请看[其他语言](#其他语言)。

![米娅](docs/screenshot.png)

## 她会做什么

- **聊天：** 语调生动的俄语语音，带一点中国口音；会记住你的计划，还会写自己的日记。
- **多语言：** 可以用中文、英语、日语、韩语和德语聊天。
- **自定义命令：** 教她一次，之后一个词就能启动整套操作，例如“学习”：播放雨声、专注 40 分钟、戴上眼镜。目前需要用俄语教她。
- **学习：** 中文课、按主题或笔记进行的口试、外语情景对话（结束后讲解错误）、辩论。
- **电脑操作：** 程序、窗口、音量、文件、笔记、提醒、天气、计算。
- **外观：** 衣柜配饰，头发、裙子和眼睛的配色，跳舞，还有一只跟在身边的小鲸鱼。

![配色](docs/colors.png)

## 安装

需要 Windows 10 或 11、[Python 3.12](https://www.python.org/downloads/release/python-31210/)（下载“Windows installer (64-bit)”）以及 [DeepSeek API](https://platform.deepseek.com) 密钥。

1. 运行 `install.bat`。它会下载所需的库、基础俄语语音和语音识别模型。
   安装程序还会让米娅随 Windows 启动，可在托盘菜单中关闭（“Автозапуск с Windows”）。
2. 将 `config/secret.example.json` 复制为 `config/secret.json`，并填入你的密钥。也可以使用环境变量 `DEEPSEEK_API_KEY`。
3. 可选：运行 `install_voice.bat`，安装更生动的俄语语音（Silero）。
4. 运行 `run.bat` 启动。

## 其他语言

刚安装好时，米娅只会说俄语。要添加中文、英语、日语、韩语和德语：

1. 先完成上面的安装，然后通过托盘图标关闭米娅。
2. 运行 `install_languages.bat`。下载量约 480 MB，请预留约 700 MB 空间。最后会播放每种语言的示例。
3. 重新运行 `run.bat`，在聊天窗口输入下面的一句：

| 语言 | 在聊天窗口输入 |
|---|---|
| 中文 | `说中文` |
| 英语 | `speak English` |
| 日语 | `日本語で話して` |
| 韩语 | `한국어로 말해 줘` |
| 德语 | `sprich Deutsch` |
| 切回俄语 | `说俄语` |

也可以在托盘菜单的“Язык”（语言）中切换。**第一次切换请打字，不要用语音：** 切换之前她只能听懂俄语。切换之后，她能同时听懂所选语言和俄语。重启后她会记住你的选择。

如果下载失败，请确认浏览器能打开 huggingface.co，然后重新运行 `install_languages.bat`。

## 隐私

密钥、记忆、日记和聊天记录保存在 `config` 文件夹中，日志保存在 `logs` 中，两者都已写入 `.gitignore`。公开你自己的副本之前，请确认其中没有 `config/secret.json`。

你的请求文本会发送给 DeepSeek。需要查看屏幕的功能还会把截图一并发送过去。

## 测试

```powershell
.venv\Scripts\python -m pytest -q tests
```

## 第三方作品

- 3D 模型与查看器：[DeepSeek-chan 3D](https://banipest.github.io/deepseek-chan-3d/)，MIT 许可证，全文见 `assets/chan3d_pet/LICENSE`。
- three.js：MIT 许可证，全文见 `assets/chan3d_pet/vendor/LICENSE`。
- 仓库不包含语音模型，由安装程序下载：Silero、Piper 和 Supertonic 3（模型采用 OpenRAIL-M 许可证）。各模型条款不同，商用前请自行确认。

本项目为个人爱好作品，与 DeepSeek 公司无关。
