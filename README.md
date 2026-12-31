# Clam Macro

Input helper for Roblox combat games (Windows).

- **Auto-run:** hold W and it double-taps W for you. Double-tapping W yourself still works normally.
- **Auto-clicker:** hold M1 to keep attacking; a single click sends a short burst.
- **Hold dash:** hold Q to press Q over and over.
- **Keybinds:** fire ability slots 1-0 from any key or mouse side button.
- **Skills:** Clam Macro finds your hotbar and lists your slots by name (names are checked against the Mighty Omega move list in `assets/skills.json`). Switch slots off so their key does nothing, skip skills that are on cooldown, and go back to your style slot after a skill (after your click, or straight away with Auto use, which clicks for you). Set which key your style is on and both wait times.
- **Stamina bar:** your stamina as a bar shaped like the game's own bar (slanted frame, a divider every quarter) in blue that you can drag anywhere on the game; the 75% divider is where sweating starts, and the number underneath. It slides smoothly as you drain and regain. Drag its corner to resize it, and set it to show only in combat or only in shift lock.
- **Look:** themes (Clam, Dark, Ice, Fire, Sakura) and your own pictures behind the side menu and inside the stamina bar.
- **Anti-AFK:** stops the 20-minute idle kick with one tap every 14 idle minutes. If you are tabbed out it waits for a pause in your typing, flicks Roblox up for a split second, and puts your window back.
- **On/off dot:** a small dot over Roblox, green when the auto features are on and red when F6 has them off. Place it with two sliders in the On screen tab.
- **Stat check:** open your stats menu in Roblox and Clam Macro saves a picture of it in the Stat check tab. Each new one replaces the last, and it lists how much each stat went up since the check before (unchanged stats left out). Can be turned off.
- **Gank alert:** an on/off switch in the Ganks tab. While it's on, getting put in combat after you've been AFK (30 s by default, adjustable) makes Clam Macro take a screenshot and show a notification. Optionally posts it to a Discord webhook and pings you. Off by default.
- **F5** shows or hides the menu, **F6** turns the auto features on or off (keybinds stay on). Change both keys in the More tab.
- Closing the window keeps it running in the tray.

## Download

Get `ClamMacro.exe` from the [latest release](../../releases/latest) and double-click it. No install needed.
Windows may say "Windows protected your PC" because the app isn't signed: click **More info → Run anyway**.
The first time you open it, it asks for an access password. Ask whoever sent you the app for it.

Click the version line at the bottom of the window to update.

If Clam Macro suddenly disappears, or Windows Security says it's a Trojan, see
[Windows Defender flagged or removed it](#windows-defender-flagged-or-removed-it).

## Windows Defender flagged or removed it

Sometimes Windows Defender quarantines Clam Macro. The app and its Start menu shortcut vanish, and
Windows Security shows something like `Trojan:Script/Wacatac.H!ml` or `Trojan:Win32/Bearfoos.A!ml`,
with "This program is dangerous and executes commands from an attacker."

**This is a false alarm.** The `!ml` at the end means Defender's machine-learning *guess*, not a
match with known malware. It often hits small unsigned apps built with PyInstaller, especially ones
that read the keyboard, send key presses, and update themselves, which is exactly what a macro does.
Clam Macro never takes commands from anywhere: it reads your keys and mouse, sends keys and clicks,
saves settings on your PC, and only goes online to check this repo for updates. All the code is
here in [`clam_macro.py`](clam_macro.py) if you want to check.

### Get it back

1. Open **Windows Security** (search for it in the Start menu).
2. Go to **Virus & threat protection → Protection history**.
3. Click the **Threat quarantined** entry that lists `ClamMacro.exe`.
4. Click **Actions → Allow on device**. If Windows asks for permission, click **Yes**.
   - *Allow on device* brings the app and shortcut back and stops Defender flagging that file
     again. *Restore* also works, but Defender may remove it again the next time it runs.
5. Open Clam Macro again. Your settings and keybinds are kept, since they're saved separately.

If the file is gone and there's no entry to restore, download `ClamMacro.exe` again from the
[latest release](../../releases/latest).

### After an update

Each new version is a new file, so Defender may flag it even if you allowed the old one. Allow it
again the same way.

### Help stop the false alarm

Report it to Microsoft so Defender stops flagging it for everyone (free, takes a few minutes):

1. Go to https://www.microsoft.com/wdsi/filesubmission and choose **Home customer**.
2. Upload `ClamMacro.exe` and pick **Incorrectly detected as malware/malicious**.
3. Paste the detection name from Protection history (for example `Trojan:Script/Wacatac.H!ml`).

Only allow a copy you downloaded from this repo's [releases](../../releases). Don't allow a
`ClamMacro.exe` that came from anywhere else.

## Build from source

Python 3 with Pillow (`pip install pillow`) to run: `python clam_macro.py`. Self-test: `python clam_macro.py --selftest`.
Release (needs PyInstaller and the GitHub CLI): bump `VERSION` in `clam_macro.py`, then run `release.ps1`.
