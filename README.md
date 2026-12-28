# Clam Macro

Input helper for Roblox combat games (Windows).

- **Auto-run:** hold W once and it double-taps W for you.
- **Auto-clicker:** hold M1 to keep attacking; a single click sends a short burst.
- **Hold dash:** hold Q to press Q over and over.
- **Keybinds:** fire ability slots 1-0 from any key or mouse side button.
- **F5** shows or hides the menu, **F6** turns the auto features on or off (keybinds stay on).
- Closing the window keeps it running in the tray.

## Download

Get `ClamMacro.exe` from the [latest release](../../releases/latest) and double-click it. No install needed.
Windows may say "Windows protected your PC" because the app isn't signed: click **More info → Run anyway**.

Click the version line at the bottom of the window to update.

## Build from source

Python 3 (stdlib only) to run: `python clam_macro.py`. Self-test: `python clam_macro.py --selftest`.
Release (needs PyInstaller and the GitHub CLI): bump `VERSION` in `clam_macro.py`, then run `release.ps1`.
