# AutoOpt AI

A Decky Loader plugin that tunes each game's graphics config files for the best visuals **and** the best performance on your SteamOS device. Enter one AI API key; after that it works by itself. If a game's settings cannot be edited from outside, it looks up which ones to choose in the game's own menu.

## How it works

1. **Trigger.** You choose games in the panel, you close a game, or a new game finishes installing and already has config files. Games that were installed before the plugin are handled the next time you close them.
2. **Scan.** It finds the game's settings: text files of any type (recognized by their content) in the Proton prefix, the install folder, Steam's `userdata` folder and, for Linux versions, the home folder, plus graphics values in the game's own Windows registry (many Unity games). It also detects your device, CPU, graphics card, memory, display, and the upscalers and frame generators in use ([which ones](#less-ghosting-with-upscalers-and-frame-generation)).
3. **Research.** With a paid Gemini key, Gemini uses Google Search. Free Gemini keys and all other providers get results from SteamDeckHQ, PCGamingWiki and ProtonDB, plus TinyFish, Tavily, Brave or DuckDuckGo.
4. **Ask.** The AI returns strict JSON edits. Every edit is checked on the device; anything unsafe is dropped.
5. **Back up, then write.** The original is stored first. Only the changed values are replaced, so comments and formatting stay the same.
   - **Nothing to edit?** Some games use binary files or store settings online. For those, the panel shows **Recommended settings ready**: press **Show Settings** and choose them in the game's menu, or let the AI do it with **Let AI Set These in the Game**.
6. **Measure and correct.** It records the game's real frame rate before and after the changes and shows whether they helped. If a game misses the FPS goal, or has room for better graphics, the settings are corrected after you close it.

## Choose games to optimize, without starting them

Press **Choose Games to Optimize**, switch on any games you want and press **Optimize**. The games stay closed, and you can keep using the device. This also works with **Auto-Optimize Games** turned off: then only the games you choose are ever optimized.

- **The game was played before:** its settings files exist, so they are edited right away.
- **The game was never started:** nearly all games create their settings files on the first start, so there is nothing to edit yet. You get a list of settings for the game's menu. After your first session AutoOpt looks for the files and edits them by itself.
- **Many games at once:** free AI plans have a daily limit (20 requests a day for Gemini's main model in December 2026, and a game needs one or two). When it is reached, the rest continue by themselves once the limit resets.

## New games: predict, then test

A new game has no guides yet, so AutoOpt predicts and then checks the prediction while you play.

1. **Predict.** The AI compares your hardware with what is known on day one: the system requirements, Valve's own test on Steam Deck and Steam Machine, the game engine and upscalers found in the game's files, early reviews, and how other games ran on your device. If nobody has tested settings for the game yet, the panel says **Predicted**.
2. **Test.** Play as usual. AutoOpt measures the FPS and, on AMD, how busy the graphics card is. It needs at least 2 minutes after the first one.
3. **Correct.** The goal is a balance of graphics and speed: 60 FPS on average on a Steam Deck. On other PCs it is a range from 60 FPS to halfway between 60 and the screen's refresh rate, for example 60 to 102 on a 144 Hz screen. FPS limits in the game's settings are switched off on PCs, and V-Sync too if the screen is faster than 60 Hz.
   - Too slow, graphics card busy: the most expensive settings go down a step.
   - Too slow, graphics card not busy: settings that load the processor go down.
   - Held down by a frame limit: limits in the game's settings are switched off. If one is set in SteamOS, the panel tells you, because AutoOpt does not change it.
   - Faster than the goal needs (above the range on a PC, 75 FPS or more on a Steam Deck): the graphics go up a step. At a steady 60 on a 60 Hz screen or a Steam Deck this needs an AMD card, because other drivers do not report whether the card has room.
   - Otherwise nothing changes.

   A heavy game may not reach 60 FPS on a Steam Deck even with low settings. AutoOpt then gets as close as it can. SteamOS reports only frames that the screen showed, so FPS above the refresh rate are not measured.

There are at most 3 corrections per game, each with its own AI request, and the third happens only if the game is too slow or held by a frame limit, so it never ends on a raise. **Optimize Now** starts over. With frame generation, only the real frames are judged (see [Less ghosting](#less-ghosting-with-upscalers-and-frame-generation)). For games without editable files, a correction is a new list for the menu.

## Install

1. Download [autoopt-ai.zip](https://github.com/Skatelo/Autoopt-AI-decky/releases/latest/download/autoopt-ai.zip). This link always gives the newest version. Do not unpack it.
2. In Decky, turn on **Settings > General > Developer mode**.
3. Choose **Developer > Install Plugin from ZIP** and pick the file.

> Tested with Decky Loader 4.0.0 and a synthetic Steam library, not yet on a physical Steam Deck. Start with one single-player game.

## Which games

| Game | What happens |
| --- | --- |
| Steam game with a settings file or registry values | Optimized automatically |
| Epic, GOG or Amazon through Heroic, Lutris games, and `.exe` files, if you added them to Steam | The same |
| Any other PC game in your Steam library | You get a list of settings, and the AI can choose them in the game's menu for you |
| A game the AI finds nothing reliable about | It says so instead of guessing |

Emulated games and store launchers are left alone.

## Let the AI use the game's menu

For games whose settings cannot be edited from outside. Game Mode only.

1. Press **Optimize Now**, so there is a list of recommended settings.
2. Start the game and wait for its main menu.
3. Open the panel and press **Let AI Set These in the Game**. The Steam menu closes and the AI starts. Let go of the controls.

It looks at a picture of the game, presses a few keys, and looks again, until the settings are chosen. Then it applies them, leaves the page and opens it again to check that the game kept them. Expect one to three minutes. **To stop it, open the Steam menu**: input only goes to the game while the game is in front.

- The panel lists every changed setting with its old value, and the settings it could not set. **Restore Original Backup** cannot undo changes made in a menu, so use that list.
- Pictures of the game go to your AI provider while it works, and only then. With a free Gemini key, Google may use them to improve its products. They are not kept on the device.
- Gemini uses its fast Flash-Lite models for this. Their free allowance is separate from the one for optimizing and, at the time of writing, about 500 pictures a day. One run takes 15 to 60. Other providers use your normal model, which must accept pictures.
- It works through keyboard and mouse input, so a game that only listens to a controller cannot be operated.

## See the FPS while you play

Switch on **Show FPS on Screen** at the top of the panel. It turns on the FPS counter that SteamOS already has (Performance Overlay Level 1, drawn by gamescope and MangoHud), so nothing is installed and no launch options are needed.

- Steam remembers the setting. It is the same one as in the **Performance** tab of the Quick Access Menu, where levels 2 to 4 add graphics card, processor and power. A level you chose there is kept until you switch the counter off.
- Steam only asks for the counter. A program of SteamOS (mangoapp) draws it, and that can crash or miss Steam's request. AutoOpt looks whether it runs, starts it again if not, and says so below the switch if that does not help.
- It needs Game Mode. AutoOpt's own measuring works with or without the counter, and the AI does not see it in its pictures of the game.

## Graphics driver

With **Tune Graphics Driver** on, AutoOpt also changes how the graphics driver treats each game. The driver itself is part of SteamOS and is updated with it; this plugin does not replace it.

**Options for one game.** The AI may choose from this list, and only if one fits the game. Most games need none.

| Option | Graphics card | What it does |
| --- | --- | --- |
| Keep compiled shaders (`__GL_SHADER_DISK_CACHE_SKIP_CLEANUP=1`) | NVIDIA | Stops the driver from deleting compiled shaders, so games with many shaders stutter less. Costs disk space. |
| Threaded OpenGL (`__GL_THREADED_OPTIMIZATIONS=1`) | NVIDIA | Uses one more processor thread for OpenGL games. |
| NGG culling (`RADV_PERFTEST=nggc`) | AMD RDNA 3 and newer | Skips hidden triangles earlier. Only if a source reports a gain for the game. |

They go into the game's launch options in Steam and work from the next start. Your own launch options stay as they are and win if they set the same thing. Launch options that are a small script are not touched, and neither are non-Steam games. **Restore Original Backup** or switching the feature off takes them out again.

**Graphics clock, tested in your game (AMD, SteamOS).** If an optimized game stays below the FPS goal, AutoOpt switches between the automatic and the high graphics clock in 40-second blocks for about 11 minutes while you play, through SteamOS's own service. The high clock is kept only if it is at least 5% faster on average, wins nearly every comparison and does not stutter more. It is on only while that game runs, and it uses more battery. On a handheld the processor and graphics share one power budget, so it can also be slower; then it stays automatic. A clock you set yourself in the Performance tab is left alone.

**When a SteamOS update changes the driver.** SteamOS updates replace the graphics driver together with the system. The settings of your games and the launch options are kept, but what was measured with the old driver may no longer be true. At every start, AutoOpt compares the installed driver versions with those of the last start. If one was updated, added or removed (or came back, because you went back to the previous SteamOS version):

- You get a message, and the **Graphics Driver** section shows the versions in use and the last change.
- The FPS measurements and the clock test start again. The first session after the change does not count, because the driver builds its shaders again and games stutter more than usual. The next one is measured, and the game shows the FPS before and after the driver change.
- A game that misses its FPS goal with the new driver gets up to two new corrections, even if it had used up its three.
- Driver options that do nothing with the new driver are taken out of the launch options, and put back if the old driver returns.

Which versions it can read: AMD and Intel (Vulkan driver, Mesa, Linux kernel) and NVIDIA on SteamOS and Arch-based systems; elsewhere Mesa, the kernel and NVIDIA. Of the kernel, only a change like 7.2 to 7.3 counts. Options that a new driver invents are not used by themselves: the list above grows with updates of this plugin.

Popular tips that are left out because they do nothing here: `mesa_glthread=true` (already the default for AMD) and `MESA_SHADER_CACHE_MAX_SIZE` (ignored with the single-file shader cache). Also left out: `ntsync` options (current Proton versions use it by themselves, and tests show about the same FPS as before) and `VKD3D_CONFIG=no_upload_hvv` (its developers say it lowers graphics performance).

Checked against Valve's own packages for SteamOS 3.9 and 3.10 (January 2027): the AMD options are in the option tables of both graphics drivers, the driver versions are read from the right place, and the clock was read, raised and reset with Valve's real `steamosctl`, talking to a simulated SteamOS service. The Steam client was simulated too, and nothing was tested on a physical device yet. The NVIDIA options were only compared with NVIDIA's documentation.

Sources: [Mesa's environment variables](https://docs.mesa3d.org/envvars.html), [NVIDIA's OpenGL settings](https://download.nvidia.com/XFree86/Linux-x86_64/580.95.05/README/openglenvvariables.html), [the NVIDIA shader cache problem in Steam](https://github.com/ValveSoftware/steam-for-linux/issues/11392), [vkd3d-proton's options](https://github.com/HansKristian-Work/vkd3d-proton#environment-variables).

## Less ghosting with upscalers and frame generation

Ghosting cannot be removed from a finished picture, but much of it has a cause that can: an upscaler that gets too few pixels, a frame generator that gets too few real frames, or effects that smear. AutoOpt works on those causes and leaves the tools alone. It reads the settings of those tools and never writes them.

**Which tools.** Any upscaler and any frame generator. What counts is how it works:

| How it works | Recognized | What AutoOpt does |
|---|---|---|
| Built into the game | DLSS, FSR 1 to 4, XeSS, TSR and others, by the names in the game's settings | Prefers the quality modes, turns motion blur off with frame generation |
| A newer version from Proton | `PROTON_FSR4_UPGRADE`, `PROTON_DLSS_UPGRADE`, `PROTON_XESS_UPGRADE` in the launch options | Keeps the game's upscaler on |
| Takes the place of the game's DLSS or FSR | OptiScaler and whatever upscaler runs inside it, Apex Neural Rendering (ANR), FSR4 Injector, HelixSR, DLSS Enabler, dlssg-to-fsr3 | Keeps the game's upscaler or frame generation on, because the tool needs it |
| Adds frames or scales on top of the game | MAKO, LSFG-VK, MultiFrameGen, and other Vulkan layers in the home folder that call themselves a frame generator or upscaler | Turns the game's own frame generation off if the tool generates frames |
| Anything else | You choose it: **Frame Generation** below the game, 2x to 6x | The same as for the row above, and real frames are counted with your number |

The choice **Frame Generation** also helps if a tool is recognized but its multiplier is not known.

**The newer upscaler (FSR 4, newest DLSS).** Newer upscalers ghost less, but cost speed. If a game has the right files, AutoOpt can switch the newer version on through the game's launch options:

| Game has | Graphics card | Launch options |
|---|---|---|
| FSR 3.1 or newer for Direct3D 12 | AMD RDNA 2 or newer, Steam Deck | `PROTON_FSR4_UPGRADE=1 FSR4_UPGRADE=1` (Proton versions differ in the name they read) |
| DLSS | NVIDIA RTX | `PROTON_ENABLE_NGX_UPDATER=1` and the override that selects the preset NVIDIA recommends |

- **Automatic:** after a play test with about 15% speed to spare, or with a graphics card that is at most 65% busy, it is switched on and measured in the next session. If the game then misses its FPS goal, it is switched off again. The game shows the FPS before and with it.
- **On** and **Off** are your decision, whatever the FPS. **On, show its version in the game** asks FSR or DLSS to write its version on the screen, so that you can see whether it really works.
- FSR or DLSS must be chosen in the game's own menu, otherwise nothing changes.
- Proton Experimental uses FSR 4 by itself on separate Radeon RX 7000 cards since September 2026. There, off needs an option of its own, so AutoOpt writes `FSR4_UPGRADE=0`. The FPS "before" may then already include FSR 4.
- If a game closes before there is any gameplay, it is switched off again, because the game may not start with it.
- Never used in games with anti-cheat, in non-Steam games, or if another tool such as OptiScaler or ANR already takes the upscaler's place. Your own launch options win.

What it costs: XDA measured FSR 4 against FSR 3.1 on a Steam Deck (through OptiScaler): 49 to 44 FPS in Shadow of the Tomb Raider, 31 to 30 in Horizon Zero Dawn Remastered. On a ROG Ally X with `PROTON_FSR4_UPGRADE=1` it was 47 to 40. AMD does not officially support FSR 4 on the Steam Deck, so it depends on the Proton version whether it works there; the version on the screen tells.

**What it changes in the game**

- With such a tool in use: motion blur, film grain, chromatic aberration, depth of field and V-Sync off. With the game's own frame generation: only motion blur off. A tool that is installed but not used for the game changes nothing.
- Only one frame generator: the game's own is turned off if a tool adds frames on top, and stays on if the tool takes its place.
- The AI prefers the upscaler's Quality and Balanced modes and lowers expensive effects first. Ultra Performance is refused below 4K. It is told to keep temporal anti-aliasing and motion vectors, which upscalers need, and to sharpen only once.
- In Unreal games that use neither DLSS, FSR nor XeSS, the AI may make the engine's own anti-aliasing (TAA, TSR) trust old frames less, which shortens trails. The values are limited, because too much of it shimmers.
- **More real frames.** With 2x frame generation, 60 FPS on screen are 30 real ones. AutoOpt reads the multiplier, counts the real frames in the play test, and lowers settings until about 45 are real (40 pass), or as many as the screen has room for (30 at 2x on a 60 Hz screen). Intel's guide for its frame generation names 40 as the minimum and 60 as better; MAKO advises extra smoothing below 45. Spare speed is not turned into heavier graphics here.

**What it tells you.** After a session, the game shows **Cleaner picture** with a tip if there is a reason: two frame generators at once, too few real frames, 3x or more where 2x would be cleaner, a low Flow Scale or a performance mode although the game runs well, a tool that was added after the game was optimized, or OptiScaler making frames from the upscaler without HUDFix, which smears text. You change those in the tool's own plugin.

**Together with MAKO.** While a game runs, MAKO 5.9 writes down what it is really doing, and AutoOpt reads that: which profile is in use (battery or charger), what you changed while playing, and whether it makes frames at all. If the graphics card has room left, AutoOpt names the next step from MAKO's own guide: MAKO FG Mode on Quality, then Camera Control; with LSFG, HDR Quality on Balanced if you play in HDR. With too few real frames it names Motion Boost, which looks smoother but softer. AutoOpt never changes MAKO's settings.

Limits: AutoOpt cannot see ghosting, it only knows its usual causes. The game's own frame generation is assumed to be 2x unless you choose something else. FSR 4 and ANR need a graphics card that can run them; AutoOpt does not install ANR or OptiScaler. The newer upscaler was tested with simulated games and a simulated Steam client, not yet on a physical device. If the number of real frames is unknown (Adaptive or Partitioned mode, MAKO settings changed in the middle of a session, different profiles for battery and charger with an older MAKO or LSFG-VK, OptiScaler's or ANR's frame generation, two generators), the session is not judged until you choose the number.

Sources: [MAKO FG guide](https://github.com/eugeniosegala/MAKO/blob/main/engine/docs/MAKO-FG.md), [XDA's FSR 4 measurements](https://www.xda-developers.com/hacked-fsr4-onto-my-steam-deck-before-valve-could-ship-it-officially/), [NVIDIA's guide for DLSS on Linux](https://docs.nvidia.com/datacenter/tesla/driver-installation-guide/latest/gaming.html), [dxvk-nvapi's driver settings](https://github.com/jp7677/dxvk-nvapi/wiki/Passing-driver-settings), [Epic's questions and answers about TSR](https://dev.epicgames.com/documentation/unreal-engine/temporal-super-resolution-frequently-asked-questions-for-unreal-engine).

## Fewer artifacts

Shimmer, bright outlines, warped edges, smeared text and coloured dots have different causes, and AutoOpt cannot see which one you have. So you tell it: **What Looks Wrong?** below the game. Three of the answers start a new optimization, the others only give tips or set a driver option.

| You see | What AutoOpt does | What it tells you |
|---|---|---|
| Shimmer or flicker | Asks the AI for a higher upscaler quality mode, no extra sharpening and no negative texture bias | With OptiScaler and FSR 4: Non-Linear sRGB Input, which can add ghosting in some games. If FSR 4 came from AutoOpt: switch it off |
| Bright outlines | Asks the AI to switch sharpening off | The other places that sharpen: OptiScaler, MAKO, Steam's Scaling Filter |
| Edges warp or tear when things move | Raises the goal from 45 to 60 real FPS if the screen has room for that | 2x instead of 3x or more below about 60 real FPS, MAKO FG Mode on Quality, Borderless for XeSS frame generation |
| Text and markers smear | | The game's own frame generation instead of one on top, OptiScaler's HUDFix Limit, 2x, MAKO FG |
| Coloured dots or blocks | AMD on Linux: adds `RADV_DEBUG=nodisplaydcc` to the launch options | Gamescope WSI in MAKO |

- **Uneven frames.** If the slowest real frames fall below half the average, generated frames jump or tear. AutoOpt then names a frame limit that your game can hold, whatever you chose above.
- **Undo.** Set the choice back to Nothing and the driver option is removed. Changed game settings stay until you optimize again or restore the original.
- With OptiScaler in an Unreal game, the AI may add `r.NGX.DLSS.DilateMotionVectors=0`, which OptiScaler's makers name against shimmering in Direct3D 11 games and for frames made from the upscaler.

Limits: some artifacts stay. A frame generator has to guess what was hidden behind a moving object, and one that sees only the finished picture cannot tell text from background. `nodisplaydcc` is a try: MAKO uses it against coloured speckles in OpenGL games, and it was not tested against speckles in other games. What it costs in FPS is not known either, so the play test starts over when you choose it. None of this was tested on a physical device yet.

Sources: [OptiScaler's wiki](https://github.com/optiscaler/OptiScaler/wiki), [MAKO's settings guide](https://github.com/eugeniosegala/MAKO/blob/main/plugin/docs/CONFIGURATION.md), [Mesa's environment variables](https://docs.mesa3d.org/envvars.html).

## Console Smoothness

On a console, a game feels smooth because every frame stays on the screen equally long, not because there are many. The switch **Console Smoothness** below a game does four things for that:

1. **A limit the game really holds.** It is set as soon as you switch this on and works from the next start of the game, without a play test. If nothing is known about the game yet, AutoOpt begins with 45 FPS on a 90 Hz Steam Deck, 30 on a 60 Hz one, and up to 60 on other devices. After the first play test it goes lower if more than 1 in 10 frames came late, or higher if the graphics card has time left. On a 90 Hz screen that is 90, 45 or 30 FPS, on 60 Hz it is 60 or 30, on 120 Hz also 40.
2. **Graphics that fit the limit.** The AI gets the limit as its goal, with about 10% of the time to spare for heavy scenes. If the game still misses it after three corrections, or the AI cannot change this game's files, the next lower rate is used.
3. **V-Sync and a short queue.** V-Sync is switched on from outside, because DXVK needs it to tie frames to the screen. At most 2 finished frames wait instead of the usual 3, and only 1 where that was measured to work, so that the limit costs as little input lag as possible.
4. **A web search for this game's own problem.** With the switch on, each optimization also searches for known fixes against uneven frame pacing, stutter and input lag in this game, and the AI gets the results.

After each play test, the game shows how many frames came in time.

**See whether it works.** Open this panel over the running game. **Live Check** at the top shows the real FPS of the last 3 seconds, without needing the FPS counter, and one of these:

| Live Check says | Meaning |
|---|---|
| Working | The game holds the limit, and at least 9 of 10 frames come in time. |
| Not active yet | The game was started without the limit. Close it fully and start it again. AutoOpt reads this from the running game itself. |
| Not working | The game runs faster than the limit, so it ignores it. |
| On, but too heavy here / uneven here | The limit is there, but the game is too slow for it at this place. |
| Paused | It cannot work with the current settings. The reason is next to it. |

| Graphics interface | Launch options |
|---|---|
| Direct3D 9 to 11 (DXVK) | `DXVK_CONFIG="dxgi.syncInterval=1;d3d9.presentInterval=1;dxgi.maxFrameLatency=2;d3d9.maxFrameLatency=2;dxgi.maxFrameRate=45;d3d9.maxFrameRate=45"` |
| Direct3D 12 (VKD3D-Proton) | `VKD3D_SWAPCHAIN_LATENCY_FRAMES=2 VKD3D_FRAME_RATE=45` |

- **Direct3D 12 games:** switch V-Sync on in the game's menu. That cannot be done from outside there.
- **Best on SteamOS 3.10** (in beta in December 2026) with Proton Experimental. Only there can DXVK name the exact screen refresh for each frame. AutoOpt notices when both are there and then uses a queue of 1. Live Check says "Mode: exact" then, and "Mode: timer" otherwise. With frame generation, V-Sync is left alone.

**Measured.** 45 FPS on a 90 Hz screen, in a Direct3D 11 test game that needs 12 ms of the processor and 10 or 17 ms of the graphics card for each frame, with V-Sync on and off. Real DXVK (2.7 and 3.2) and gamescope's own Vulkan layer, but on a busy server: the screen and the graphics card's time were simulated. Averages of 20 runs each on 3.10 and 40 on 3.9:

| | Even frames | From input to screen |
|---|---|---|
| **SteamOS 3.10: Console Smoothness** | 96% | 46 ms |
| SteamOS 3.10: [frame-pacer](https://github.com/endjynn/frame-pacer), a free limiter for Linux | 94% | 62 ms |
| SteamOS 3.10: Console Smoothness before version 1.22 | 84% | 52 ms |
| **SteamOS 3.9: Console Smoothness** | 77% | 36 ms |
| SteamOS 3.9: frame-pacer | 92% | 63 ms |
| SteamOS 3.9: Console Smoothness before version 1.22 | 77% | 35 ms |

So on SteamOS 3.10 it is at least as even with clearly less input lag. On SteamOS 3.9 it has much less input lag, but frame-pacer is more even, and version 1.22 changes nothing there. On a real device the lag is higher, because the controller, SteamOS and the panel add to it.

- **Why not Frame Limit in the Steam menu?** It is the more even one, and DXVK's makers recommend it over their own. But it adds input lag: [one player filmed](https://github.com/ValveSoftware/gamescope/issues/474) about 156 ms with it and 80 ms with the game's own limit, at 30 FPS. That was in 2022, and it has become better since. If the picture is still uneven with Console Smoothness, switch it off and use Steam's. Never use both.
- **With frame generation** it works with LSFG-VK, where real frames are limited, and with MAKO, where AutoOpt names the number for MAKO's own Real FPS Limit. OptiScaler and the game's own frame generation are left alone, because a limit would count their frames too.
- **If it does nothing** (games with Vulkan or OpenGL), AutoOpt notices in the play test, switches it off and says so. If your own launch options are in the way, it says so at once.
- `DXVK_FRAME_RATE`, which many guides name, was removed in DXVK 3.0.

Limits: a limiter cannot remove stutter from loading or from building shaders. It needs **Tune Graphics Driver** and is not available for non-Steam games. Nothing was tested on a physical device yet.

The idea comes from [framepacer](https://store.steampowered.com/app/4874400/framepacer/), a paid limiter for Windows. It was not compared, because it is made for Windows. AutoOpt uses none of its code. Sources: [DXVK's settings](https://github.com/doitsujin/dxvk/blob/master/dxvk.conf), [vkd3d-proton's options](https://github.com/HansKristian-Work/vkd3d-proton#environment-variables).

## Hidden cores

The **Hidden Cores** section checks whether anything on this PC is switched off and could be turned on: disabled CPU threads, multithreading, disabled graphics cores, and a graphics card running with fewer PCIe lanes than its slot offers.

- **CPU:** reports threads that are offline or multithreading (SMT) that is switched off, with where to turn it on: a command if the system switched it off, otherwise the BIOS. Cores that modern CPUs leave out are burnt off at the factory, and no software can switch them on.
- **NVIDIA graphics:** names the card's family and whether its disabled cores can be reached.
  - RTX 20 and GTX 16: the free, open-source [nv-uefi-unlocker](https://github.com/physicsdolphin/nv-uefi-unlocker) can switch on whole TPCs and GPCs. Reported: RTX 2060 (TU104 build) 30 to 44 SMs, GTX 1650 (TU106 build) 14 to 36 SMs.
  - RTX 40: it can switch on healthy left-off SM blocks on some cards (RTX 4080 76 to 80 SMs, RTX 4050 laptop 20 to 24 SMs). Measured gains are usually 0 to 3%.
  - RTX 30 and RTX 50: no way to switch cores on is known.
- **AMD:** the BC-250 APU can gain 40 compute units (from 24) and 8 CPU cores (from 6) with [bc250-cu-live-manager](https://github.com/WinnieLV/bc250-cu-live-manager). Radeon cards and the Steam Deck's chip have no known unlock.
- **PCIe link:** a card running at x4 or x8 of an x16 slot is flagged; reseating or moving it to a faster slot fixes it.

**The plugin cannot switch graphics cores on by itself.** It runs before the graphics driver loads, from a USB stick at boot (or, on the BC-250, with root), which a user-space plugin cannot do. It has to be done again after every boot, it can mean turning Secure Boot off, and a core that was switched off because it is faulty can crash games. A full power-off restores the card. On a Steam Deck these tools do not apply.

Sources: [nv-uefi-unlocker README and compatibility table](https://github.com/physicsdolphin/nv-uefi-unlocker/blob/main/docs/compatibility.en.md), [Tom's Hardware on the RTX 40 core unlock](https://www.tomshardware.com/pc-components/gpus/free-tool-unlocks-disabled-cuda-cores-on-rtx-40-series-gpus-without-a-vbios-flash-rtx-4080-hits-rtx-4080-super-core-count-while-rtx-4050-laptop-gains-20-percent-more-cores), [RigSight's test summary](https://rigsight.app/blog/unlock-rtx-40-cuda-cores), [BC-250 CU Live Manager](https://github.com/WinnieLV/bc250-cu-live-manager).

## Did it help? FPS before and after

The plugin measures while you play and compares the original settings with the optimized ones: average FPS and the 1% low (the slowest 1% of frames, which you feel as stutter). There is nothing to turn on.

1. Play the game for at least 5 minutes, then close it. This is **Before**. The game is optimized now.
2. Play the same part again for at least 5 minutes and close it. This is **After**, and the verdict appears in the panel.

If a game was optimized before it was measured, press **Restore Original Backup**, play 5 minutes, close the game, press **Optimize Now** and play again.

- A comparison needs 2 measured minutes on each side. The first minute of a session and pauses over one second (loading, sleep) are left out. At most 30 minutes per side are kept.
- Different places in a game run at different speeds, so play the same part. Only a change of 10% or more in average FPS counts as better or worse. The 1% low is shown but does not decide, because it varies a lot between sessions.
- A frame limit or the display's refresh rate hides improvements. The panel says so when a side was held at one speed.
- Frames added by a frame generator (a tool or the game's own) are counted, because they are shown. The panel mentions it.
- Tested with gamescope 3.17.4 on a virtual screen, using its older frame timing mode. The timing mode that gamescope 3.16.22 and newer use by default needs a real display and is not tested yet.
- The numbers come from gamescope, the SteamOS compositor. This needs Game Mode and gamescope 3.16.15 or newer. Measuring uses about 1 to 2% of one CPU core.

## API keys

**From your phone (easiest):** press **Enter Keys on Phone (QR Code)**, scan the code with a phone on the same Wi-Fi (or open the link shown), paste the keys and press **Save & Test**. The result appears on both screens.

- The page is served by your Steam device itself. No outside server is involved.
- The link is random, works only while that window is open, for at most 10 minutes, and closes after the keys work. Saved keys are never shown on it.
- The page is not encrypted (`http://`), because browsers accept no certificate for a home network address. Someone on the same network could read what you send, so do not use public Wi-Fi.
- If the phone cannot open the link, check that both are on the same network. Guest Wi-Fi often blocks devices from reaching each other.

**On the device:** Select **AI API Key**, then type the key or use **Paste** on the on-screen keyboard. The text below the field shows how many characters arrived. Press **Save & Test Key**: it sends a real request and tells you whether the key works. A search key is tested the same way.

A free key from [Google AI Studio](https://aistudio.google.com/apikey) is enough. Google Search is not part of the free tier, so the plugin then uses the Steam store, SteamDeckHQ, PCGamingWiki, ProtonDB and a web search. On the free tier, Google may use what you send to improve its products.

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

Keys are stored unencrypted in `settings.json`, readable only by your user (mode `0600`). They are never logged and never sent back to the UI. The AI provider receives the game name, hardware summary, detected tools and graphics settings, and the measured FPS and names of up to 8 other games. File paths outside the game's folders, account names and IDs are left out.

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

- In launch options, only adds or removes the driver options listed above.
- Never edits Steam files, `OptiScaler.ini`, `anr.ini`, MAKO / LSFG / Vulkan configs, or anything that is not a plain-text settings file. Save games, notes and data shipped with a game are ignored.
- Never writes while the game or its Wine process is running. If one file fails, all files of that game are rolled back.
- Never touches the install folder of a game with anti-cheat.
- Never changes resolution, window mode, language, controls, audio or account settings.
- In the Windows registry, only graphics values of the game itself can be seen or changed. Many games keep progress there too, so a restore resets only the graphics values.
- If several games share one Windows folder, its registry is left alone and only folders named after the game are searched.
- New settings are added only to Unreal's per-user `Engine.ini`, and only from a short list of numeric console variables.
- When an upscaler or frame generator is in use for the game: motion blur, film grain, chromatic aberration, depth of field and V-Sync are turned off, and in-game frame generation is turned off if an external one is present. If a tool takes the place of the game's own upscaler or frame generation, that stays on.
- No FPS cap below your display's refresh rate in the game's settings. Only **Console Smoothness** sets one, in the launch options, if you switch it on.
- In a game's menu: starts only when you press the button, and never in a game with known anti-cheat files. It never activates items named like a store, purchase, new game, delete, reset, quit, account or online play. It confirms or changes an item only after a picture showed that this item is highlighted. These checks rely on the AI reading the picture correctly, so stay nearby.

**Restore Original Backup** puts the first originals back and stops automatic runs for that game until you press **Optimize Now**.

## Limits

- Games started from outside Steam are not noticed. Add them to Steam first.
- Settings in binary files, encrypted files or on a server are not edited, because a wrong byte can break them. Those games get recommendations, which the AI can choose in the game's menu.
- Not every anti-cheat leaves files that the plugin can recognize. Do not let the AI use the menu of an online competitive game.
- Some games reset their files or ignore registry values at startup. The FPS comparison shows whether the changes had an effect.
- Named options such as `DepthOfField=High` are only turned off when the AI knows the right word for that game.
- Predictions can be wrong, most of all for a new game. The play test corrects them, but only if you play at least 3 minutes in Game Mode.
- Results slower than before are reported but not undone. Use **Restore Original Backup**.
- After docking to a different display, press **Re-Optimize Now**.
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
pnpm run test:ui
pnpm run typecheck
```

To publish a release, raise `version` in `package.json` and push to `main`. GitHub Actions tests and builds it, then creates the tag and the release with the ZIP. If a test fails, nothing is published.

| File | Purpose |
| --- | --- |
| `main.py` | Methods called by the UI |
| `py_modules/autoopt/engine.py` | Triggers, queue and the optimization pipeline |
| `py_modules/autoopt/detector.py` | Steam libraries, hardware, config files, plugin stack |
| `py_modules/autoopt/shortcuts.py` | Non-Steam games: Heroic, Lutris and plain `.exe` |
| `py_modules/autoopt/fps.py` | FPS measurement through gamescope, before/after verdict |
| `py_modules/autoopt/drivers.py` | Driver options and the graphics clock test |
| `py_modules/autoopt/pace.py` | Console Smoothness: the limit and its launch options |
| `src/drivers.ts` | Writes the driver options into Steam's launch options |
| `py_modules/autoopt/screen.py` | Pictures of the game and input, through gamescope and X11 |
| `py_modules/autoopt/menu.py` | The AI in a game's menu, and its rules |
| `src/overlay.ts` | Switches the FPS counter of SteamOS on and off |
| `py_modules/autoopt/search.py` | Web research |
| `py_modules/autoopt/ai_client.py` | AI providers |
| `py_modules/autoopt/prompt.py` | Prompt |
| `py_modules/autoopt/patcher.py` | JSON validation, safety rules, edits, backups |
| `py_modules/autoopt/store.py` | Settings, keys and game state |
| `src/` | Quick Access Menu UI and Steam game events |
