# AutoOpt AI

A Decky Loader plugin that tunes each game's graphics config files for the best visuals **and** the best performance on your SteamOS device. Enter one AI API key; after that it works by itself.

## How it works

1. **Trigger.** You close a game, or a new game finishes installing and already has config files. Each game is optimized once. Games that were installed before the plugin are handled the next time you close them.
2. **Scan.** It finds graphics `.ini` / `.cfg` / `.json` files in the Proton prefix and the install folder, and detects your device, CPU, graphics card, memory, display, and MAKO, OptiScaler, LSFG-VK or MultiFrameGen.
3. **Research.** With a paid Gemini key, Gemini uses Google Search. Free Gemini keys and all other providers get results from SteamDeckHQ, PCGamingWiki and ProtonDB, plus TinyFish, Tavily, Brave or DuckDuckGo.
4. **Ask.** The AI returns strict JSON edits. Every edit is checked on the device; anything unsafe is dropped.
5. **Back up, then write.** The original is stored first. Only the changed values are replaced, so comments and formatting stay the same.

## Install

1. Download [autoopt-ai.zip](https://github.com/Skatelo/Autoopt-AI-decky/releases/latest/download/autoopt-ai.zip). This link always gives the newest version. Do not unpack it.
2. In Decky, turn on **Settings > General > Developer mode**.
3. Choose **Developer > Install Plugin from ZIP** and pick the file.

> Tested with Decky Loader 4.0.0 and a synthetic Steam library, not yet on a physical Steam Deck. Start with one single-player game.

## API keys

Select **AI API Key**, then type the key or use **Paste** on the on-screen keyboard. The text below the field shows how many characters arrived. Press **Save & Test Key**: it sends a real request and tells you whether the key works. A search key is tested the same way.

A free key from [Google AI Studio](https://aistudio.google.com/apikey) is enough. Google Search is not part of the free tier, so the plugin then uses SteamDeckHQ, PCGamingWiki, ProtonDB and a web search. On the free tier, Google may use what you send to improve its products.

**Web search:** DuckDuckGo works without a key but often blocks automated searches. TinyFish is free too and more dependable: create a key at [agent.tinyfish.ai/api-keys](https://agent.tinyfish.ai/api-keys), choose **TinyFish** under **Search Provider** and enter it there. The plugin sends two searches per game. If TinyFish fails or reaches its limit, DuckDuckGo takes over.

Or put a `keys.env` file in `~/homebrew/settings/autoopt-ai/` and restart Decky:

```ini
GEMINI_API_KEY=...
# or OPENAI_API_KEY, ANTHROPIC_API_KEY, DEEPSEEK_API_KEY, OPENROUTER_API_KEY
# optional:
TINYFISH_API_KEY=...
TAVILY_API_KEY=...
BRAVE_API_KEY=...
AI_PROVIDER=gemini
AI_MODEL=
CUSTOM_BASE_URL=http://192.168.1.10:11434/v1
```

The file is imported again only when its content changes. You can delete it afterwards.

Keys are stored unencrypted in `settings.json`, readable only by your user (mode `0600`). They are never logged and never sent back to the UI. The AI provider receives the game name, hardware summary, detected tools and graphics settings. File paths outside the game's folders, account names and IDs are left out.

## AI models

Leave **Model Name** empty to always use the newest model. The plugin checks once a day:

| Provider | Newest version of | How |
| --- | --- | --- |
| Gemini | Gemini Helium | Google's live model list |
| OpenAI | GPT Sol | OpenAI's live model list |
| Claude | Claude Sonnet | Anthropic's live model list |
| DeepSeek | DeepSeek Flash | `deepseek-flash`, which DeepSeek keeps current |
| OpenRouter | Gemini Helium | `~google/gemini-helium-latest`, which OpenRouter keeps current |

These are each provider's everyday models, not the most expensive ones. If the list cannot be read, or your account cannot use the newest version yet, the version built into the plugin is used. A model name you enter yourself is never replaced. A custom endpoint always needs a model name.

## Safety rules

These are enforced in code, whatever the AI answers:

- Never edits Steam files, launch options, `OptiScaler.ini`, MAKO / LSFG / Vulkan configs, or anything other than `.ini`, `.cfg` and `.json`.
- Never writes while the game is running. If one file fails, all files of that game are rolled back.
- Never touches the install folder of a game with anti-cheat.
- Never changes resolution, window mode, language, controls, audio or account settings.
- New settings are added only to Unreal's per-user `Engine.ini`, and only from a short list of numeric console variables.
- When an upscaler or frame generator is found: motion blur, film grain, chromatic aberration, depth of field and V-Sync are turned off, and in-game frame generation is turned off if an external one is present. If OptiScaler uses the game's own frame generation as its input, that stays available.
- No FPS cap below your display's refresh rate.

**Restore Original Backup** puts the first originals back and stops automatic runs for that game until you press **Optimize Now**.

## Limits

- Steam games only, not non-Steam shortcuts.
- Games that keep graphics settings in the registry, binary files or other formats are reported as "No graphics config found yet".
- Named options such as `DepthOfField=High` are only turned off when the AI knows the right word for that game.
- FPS is not measured. Settings are chosen from your hardware, the game's current values and online guides.
- Each game is optimized once. After docking to a different display, press **Re-Optimize Now**.
- Video memory is only read for AMD cards. For NVIDIA and Intel the AI goes by the card's name.
- A model family that a provider renames or replaces needs a plugin update.
- DuckDuckGo sometimes blocks automated searches. SteamDeckHQ, PCGamingWiki and ProtonDB are queried directly, so research still works.

## Development

Needs Node.js 16.14+, pnpm 9 and Python 3.

```bash
pnpm i && pnpm run build
pnpm run package   # creates out/autoopt-ai-v<version>.zip
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
pnpm run typecheck
```

To publish a release, raise `version` in `package.json` and push to `main`. GitHub Actions tests and builds it, then creates the tag and the release with the ZIP. If a test fails, nothing is published.

| File | Purpose |
| --- | --- |
| `main.py` | Methods called by the UI |
| `py_modules/autoopt/engine.py` | Triggers, queue and the optimization pipeline |
| `py_modules/autoopt/detector.py` | Steam libraries, hardware, config files, plugin stack |
| `py_modules/autoopt/search.py` | Web research |
| `py_modules/autoopt/ai_client.py` | AI providers |
| `py_modules/autoopt/prompt.py` | Prompt |
| `py_modules/autoopt/patcher.py` | JSON validation, safety rules, edits, backups |
| `py_modules/autoopt/store.py` | Settings, keys and game state |
| `src/` | Quick Access Menu UI and Steam game events |
