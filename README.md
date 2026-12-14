<img src="macos/icon/icon.png" width="128" alt="">

# Work overlay

> This is a personal project, built for my own use and shared as is. It is not meant as a public
> product: there is no support, things may break or change without notice. It is not affiliated with
> Anthropic.

The interface is in French or English. It follows the system language (French on a French system,
English otherwise); pick another one in the menu, under **Langue** / **Language**. This page quotes the French labels.

A small always-on-top panel that shows what Claude Code is doing right now:

- your plan quotas (5-hour session, week, per model) with time until reset;
- tokens used in the last 5 hours and today;
- every open Claude Code session: project, status, title and last action, how full its context is,
  plus the git branch of its folder with the number of uncommitted files, the lines added and removed
  and the state of the branch's pull request;
- the subagents each session is running, and what they are doing.

## Install

Each command block downloads the latest
[release](https://github.com/Witrix/work-overlay/releases/latest) and starts the overlay. Claude
Code must be installed and logged in. Once installed, the overlay offers its own updates (see
[Updates](#updates)).

**macOS** (14+, Apple silicon)

```sh
curl -LO https://github.com/Witrix/work-overlay/releases/latest/download/WorkOverlay.zip
unzip WorkOverlay.zip && rm WorkOverlay.zip
mv WorkOverlay.app /Applications/
open /Applications/WorkOverlay.app
```

On first launch, allow access to `Claude Code-credentials` in the keychain. More in
[macOS](#macos).

**Linux** (Python 3 + GTK 3)

Install the system packages listed in [Linux](#linux), then:

```sh
mkdir -p ~/work-overlay && cd ~/work-overlay
curl -L https://github.com/Witrix/work-overlay/releases/latest/download/work-overlay-linux.tar.gz | tar -xz
python3 linux/work_overlay.py
```

**Windows** (10 or 11, Python 3.9+), in PowerShell:

```powershell
mkdir $HOME\work-overlay; cd $HOME\work-overlay
curl.exe -LO https://github.com/Witrix/work-overlay/releases/latest/download/work-overlay-windows.tar.gz
tar -xzf work-overlay-windows.tar.gz
pythonw windows\work_overlay.py
```

More in [Windows](#windows).

To start it at every login, tick **Lancer au démarrage** in the overlay's menu. To run it from the
sources instead, clone the repository and follow the section of your platform.

The app was called Claude overlay before. A copy installed under that name cannot update itself to
this one: install it again with the commands above, then delete the old copy. Your Linear key and
your Linux settings are picked up from the old name.

## How it works

Quotas refresh every 5 minutes (slower when the API rate-limits). Each session has a stop button that
ends its Claude Code process, after a confirmation. At launch, and from the menu (**Vérifier les
mises à jour**), the app checks this repository for a newer release. It shows the release notes and
asks before it installs: nothing is downloaded or run without your confirmation. It then checks the
download's signature, replaces itself and restarts (see [Updates](#updates)).

It reads Claude Code's local files in `~/.claude` (or `$CLAUDE_CONFIG_DIR`). For quotas it calls
`https://api.anthropic.com/api/oauth/usage` with your Claude Code login token. This endpoint is not
documented by Anthropic and may change.

## macOS

Native Swift app, no dependencies (macOS 14+, Apple silicon). Build it from the sources (needs the
Xcode command line tools):

```sh
cd macos
./build.sh
open WorkOverlay.app
```

Or download `WorkOverlay.zip` from the latest release and unzip it. The app is not notarized, so
macOS blocks a copy downloaded with a browser: clear the quarantine flag once with
`xattr -dr com.apple.quarantine WorkOverlay.app`.

The token is read from the macOS keychain: on first launch, allow access to
`Claude Code-credentials`. The ✨ menu bar icon shows/hides the panel, toggles click-through and
collapses it. Drag the panel to move it. Tick **Lancer au démarrage** in that menu to open the app
when you log in (it appears in System Settings → General → Login Items; if macOS asks for approval,
that pane opens).

The same menu opens from the `⋯` button in the panel header. It also has:

- **Garder la liste cliquable**, under **Clics traversants**, with an animal: clicks go through the
  animal and its rings, to the window behind, while the session list under it stays clickable.
  It takes effect while click-through is ticked.

- **Affichage**: **Panneau** (the default), **Tamia**, **Shuby** or **Telula**. Tamia is a small round overlay with the chipmunk of
  the logo, animated by what your sessions do: it types on its tablet while a session works, puts it
  down and waves at you under an orange "!", the disk's edge pulsing orange, when one waits on you (even if another one works), rests when they are idle and falls asleep after
  3 minutes without activity. It faces you; when the mouse moves, it turns its head and its
  eyes to follow it. Two rings circle around it, the 5-hour session (inside) and the week,
  open at the bottom with their percentage in the gap, preceded by S or W. The coffee cup in the top
  right corner keeps the display awake, like the panel's button (orange while it does). Below it, the sessions
  are listed as in the panel: the first 3 when it is collapsed, all of them with their details when
  it is expanded. The chevron under the list toggles between the two, like the panel's. Hover the chipmunk for the details, drag it to move it. A click on
  it brings forward the first session that waits on you, else the first one that works, like a click on that session;
  when none does, it opens the menu, which a right-click always opens. **Shuby** is the same overlay with a long-haired tortoiseshell tabby cat in place
  of the chipmunk, sitting on a window sill next to a plant: green eyes, white chin and bib, a red bow and a fluffy ringed tail.
  Instead of the tablet, it plays with a yarn ball while a session works (at rest, its paws are empty): it swipes it across the floor with one paw,
  the ball hops and rolls, its loose end trailing, and the other paw swipes it back; its pupils widen and its tail
  swishes. Unlike Tamia, it always follows the mouse with its head and its eyes, as long as it is awake. When a session waits on you, it scratches at your screen with both paws in turn,
  claws out. When it sleeps, it curls up in a ball on the floor, its tail wrapped around it. Through the window, the sky
  shows the weather of the city set with **Météo…**, like Telula's, and by fair days a butterfly flutters outside. **Telula** is the same overlay with a black tricolour miniature American shepherd in
  place of the chipmunk, in front of the sea: tongue out while it pants and a wagging tail. Instead of the tablet, it
  passes a tennis ball from one paw to the other while a session works (no ball at rest), following it with its head, and it hugs a
  bone when it sleeps. The sky shows the weather of the city set with **Météo…** in the **Affichage** menu (sun, clouds,
  fog, rain, snow or storm, and the night there), read from [Open-Meteo](https://open-meteo.com) every 2 hours; only
  the city name is sent. Without a city, the sky stays sunny. Tamia keeps its dark room, with the clouds, rain, snow,
  fog or storm of that city passing in front of it.
- **Animation**, shown with an animal: **Auto** (the default) follows your sessions; **Travaille**, **T'attend**,
  **Au repos** or **Dort** keeps the animal in that animation, whatever the sessions do, until you pick **Auto** again.
- **Nouvelle session…**, also the **Nouvelle session** button under the quotas: opens Claude Code in a folder you
  pick, with an optional prompt, an optional Linear issue and an optional branch, like **Lancer un
  skill** below but without a skill.
- **Dossier par défaut**: the folder the skill and new-session dialogs preselect. **Le dernier
  utilisé** (the default) preselects the folder you launched in last; **Choisir un dossier…** sets a
  fixed one, which comes first in the list even when it is not a recent repo. Routines keep their
  own `cwd`.
- **Ouvrir les sessions dans**: where new sessions, skills and routines open by default (see
  [Where sessions open](#where-sessions-open)). The skill and new-session dialogs preset their
  **Ouvrir dans** choice to it; change it there for a single launch.

- **Derniers artifacts**: the 15 artifacts published most recently in the last 30 days, read from
  your local transcripts. Click one to open it in the browser. An artifact deleted on claude.ai
  still shows.
- **Lancer un skill**: your skills, grouped by plugin. Pick one, then choose the repo, optional
  arguments, an optional Linear issue and an optional branch. Claude Code opens in Terminal in that
  repo, on that branch (created if needed), and runs `/plugin:skill <issue> <arguments>`. With
  "Worktree séparé" ticked (the default), the branch is checked out in its own folder,
  `<repo>-worktrees/<branch>`, so your working copy and the sessions running in it are untouched;
  running the same branch again reuses that folder.
- **Worktrees…**: lists every worktree of your recent repos (the ones made here and any other),
  with its branch and its state: merged, not merged, or with uncommitted changes. Tick the ones to
  delete and click **Supprimer la sélection**; one with uncommitted changes asks again before its
  changes are lost. Branches are kept. `./clean-worktrees.sh --list <repo>...` prints the same list.
- **Nettoyer les worktrees…**: opens a terminal that lists the worktrees of your recent repos and
  removes, after a y/N confirmation, those whose branch is merged (its remote branch is deleted, or
  it is pushed and contained in the default branch). Worktrees with local changes and branches
  never pushed are kept, and the branches themselves are never deleted. Same script by hand:
  `./clean-worktrees.sh [--yes] <repo>...`. Tick
  "Pousser la branche" to run `git push -u origin <branch>` when Claude exits; it pushes the commits
  that exist then, it does not commit for you.

### Where sessions open

Pick the default in the menu → **Ouvrir les sessions dans**. It lists only what is installed on
this computer (checked when the overlay starts): the terminal always, VS Code when it is installed
(Linux and Windows: when the `code` command is on the PATH), the desktop app when it handles
`claude://` links, herdr when the `herdr` command is found (Linux: or the herdr desktop app's
`herdr-app`). A routine whose `open` names something
missing opens in the default instead.

- **iTerm2** (macOS, the default when installed) or **Terminal** (the default otherwise; Linux: the
  terminal described in [Linux](#linux); Windows: PowerShell). Claude starts with the prompt and
  runs it. Every option applies: model, effort, permission mode, branch push. Several sessions at
  once open as tabs of one iTerm2 window, or as separate Terminal windows.
- **VS Code**: opens the folder in VS Code, then a Claude Code panel of the Claude extension with
  the prompt filled in. You press Enter to send it. The routine's `model`, `effort` and
  `permissionMode` and the branch push are not applied. On Linux and Windows the `code` command
  must be on the PATH.
- **Claude (app de bureau)**: opens a Code session in the Claude desktop app, in that folder, with the
  prompt filled in. The app asks you to confirm the folder each time; same limits as VS Code.
- **herdr**: creates a workspace in [herdr](https://herdr.dev) for the folder and runs the session in
  it, with every option, as in a terminal. herdr must be running (start `herdr` first) and on the PATH.
  On Linux, when the herdr desktop app is installed (`herdr-app` on the PATH or in `~/.local/bin`),
  each session gets its own space in it instead, named after its branch (or its folder).

With a branch, the overlay switches it or creates its worktree before it opens VS Code or the
desktop app, so they open in the right folder.

### Linear issues in the skill dialog

The skill dialog can list your Linear issues, so you can run a skill on one without typing its
identifier. It needs a Linear personal API key, stored in the macOS keychain.

Set it up once:

1. In Linear, open Settings → Security & access → Personal API keys and create a key. It starts
   with `lin_api_`. Read access is enough.
2. Store it in the keychain. The command asks for the key: paste it and press Enter (nothing is
   displayed while you paste).

   ```sh
   security add-generic-password -s work-overlay-linear -a "$USER" -w
   ```

3. Wait a minute: the overlay reads the key again every 60 seconds, no restart needed. To check
   right away, run the app with `--dump` (see Debug): it prints `linear: N issues` and the list, or
   `linear: unavailable` when the key is missing or rejected.

Use it:

1. Open the menu → **Lancer un skill** and pick a skill.
2. In the second dropdown, pick an issue. It lists up to 40 issues assigned to you that are started
   or to do, the most recently updated first.
3. The branch field fills with a name built from the issue: `fix/eng-124-crash-on-save` when the
   issue has a bug or fix label, or "bug" / "fix" in its title, and `feat/eng-123-share-video…`
   otherwise. Change it, or empty it to stay on the current branch.
4. Click **Lancer**. The issue identifier goes in front of your arguments: the skill runs as
   `/plugin:skill ENG-123 <arguments>`.

To change the key, run the same command with `-U`. To remove it:

```sh
security add-generic-password -U -s work-overlay-linear -a "$USER" -w
security delete-generic-password -s work-overlay-linear
```

The key is only sent to `https://api.linear.app/graphql`.

Other behaviours:

- **Close idle sessions**: when some sessions have done nothing for more than an hour (not working,
  no activity), a **Fermer les sessions inactives depuis 1 h** button shows under the session list.
  It lists them and asks before it stops their Claude Code processes, like each session's stop button.
- **Click a session** to bring its app to the front. VS Code opens the window of the session's
  folder, and the session's own tab when it runs in the Claude extension; Terminal and other apps
  are raised, not the exact tab.
- **Pull request**: when the session's branch has a pull request on GitHub, its number follows the
  branch, with the state of its checks (`CI ✓`, `CI ✗`, `CI …`) and of its review (approved, changes
  requested, in review), or merged / closed. Click it to open the PR. A notification tells you when
  its CI fails or turns green, when it is approved or changes are requested, and when it is merged.
  It needs the [GitHub CLI](https://cli.github.com) installed and logged in (`gh auth login`); the
  overlay runs `gh pr view <branch>` in the session's folder every 2 minutes (5 when the branch has
  no PR yet), never on `main` or `master`.
- **Context**: next to the tokens, a small ring fills up with the session's context, measured on
  the last reply. 100 % is where Claude Code compacts the conversation by itself, learned per model
  from the last automatic compaction in your transcripts of the last 30 days; it turns orange from
  75 % and red from 90 %, time for a `/compact` or a fresh session. For a model that never compacted
  in that time, the token count shows instead (`ctx 72k`). Hover it for the percentage and the details.
- **Quota notifications**: a notification with a sound when a quota crosses 80 %, then 95 %. macOS
  shows them under "Script Editor"; allow its notifications in System Settings if none appear.
- **Keep the display awake**: the **Garder l'écran allumé** button under the quotas, the item of the
  same name in the menu, or the coffee cup in the header of the collapsed panel runs `caffeinate -d`
  until you click it again or quit the overlay. The menu item is ticked and the cup is orange while it runs.
- **Weekly pace**: the weekly gauges are split in fifths, one per working day (Monday to Friday) of
  the quota's week, the reset day being the first. A small triangle marks today's fifth: on a weekend
  it stays on the Friday's, or on the Monday's when the week starts on a weekend. It is green while the
  week's usage stays under today's share (20 % a weekday), orange in the last quarter of today's 20 %,
  red once past it.

### Routines

A routine is a prompt that Claude Code runs for you, at a set time or when you click it: a morning
summary, a branch cleanup, a weekly review. What it does is yours to write; the overlay only starts
it. Claude uses your own connectors (Linear, Slack…), skills and repos.

Your routines live in `~/.config/work-overlay/routines.json`. Menu → **Routines** lists them:
click one to run it now. **Modifier les routines…** opens the file, creating it with these two
examples the first time:

```json
[
  {
    "name": "Point du matin",
    "at": "09:00",
    "days": ["mon", "tue", "wed", "thu", "fri"],
    "cwd": "~",
    "prompt": "Résume ce que j'ai fait hier dans mes dépôts git (commits, branches, changements non commités) et dis-moi ce qui reste en cours."
  },
  {
    "name": "Branches à nettoyer",
    "cwd": "~",
    "ui": "choices",
    "model": "haiku",
    "effort": "low",
    "prompt": "Dans mes dépôts git, trouve les branches locales déjà fusionnées. Pour chacune, propose la commande git qui la supprime."
  }
]
```

- `name`: shown in the menu.
- `prompt`: what Claude runs, plain text or a skill (`/my-skill`).
- `cwd`: the folder Claude starts in.
- `at`: once a day from that time on. If your Mac is off or asleep at 9:00, the routine starts the
  first time the overlay runs after it, that same day. Without `at` (like the second example), the
  routine only runs when you click it.
- `days`: optional, `mon` … `sun`; every day when left out.
- `ui`: how the routine shows up. By default it opens in a terminal like any Claude session, and
  can ask you questions there. With `"choices"`, Claude works in the background (about 30 s) and
  the overlay shows what it proposes in a window with checkboxes, grouped by section: tick what you
  want, click **Lancer la sélection**, and each ticked item opens its own Claude session, where
  sessions open (see `open` below). Hover a checkbox to see the command it runs. In iTerm2, the
  sessions open as tabs of one window (macOS asks once to let the overlay control iTerm); in
  Terminal, each opens its own window. On Linux, each opens its own terminal window.
- `open`: optional, where this routine opens, overriding the menu's default: `"terminal"`,
  `"iterm"` (macOS), `"vscode"`, `"desktop"` or `"herdr"` (see [Where sessions open](#where-sessions-open)). For a
  `choices` routine, it is where the items you tick open.
- `model` and `effort`: optional, passed to Claude (`"haiku"`, `"sonnet"`…; `"low"` … `"max"`).
  Without them the routine uses your default model. A routine that only gathers and sorts
  information rarely needs more than `"haiku"` with `"low"` effort: about 25 times cheaper, and
  for a Linear recap it gave the same result.
- `permissionMode`: optional, the permission mode of the Claude sessions the routine opens (the
  routine itself in a terminal, or the items you tick in its window), e.g. `"auto"` so they run
  without stopping at each permission prompt.
- `allowedTools`: for a `choices` routine only. Claude can't ask for permissions in the
  background, so list the tools it may use, e.g. `["mcp__claude_ai_Linear"]` for every Linear tool,
  or `["Bash(git log:*)"]` for one command. Reading files needs nothing.

Each run costs what a Claude session on that model costs: a few cents on Haiku, closer to a dollar
on the largest models.

For anything longer than a line, write the routine as a personal skill in
`~/.claude/skills/<name>/SKILL.md` and use `/<name>` as its prompt. A choices routine that reads
your Linear issues and proposes a review, a test or a prep for each, for example, is a skill
describing your statuses, your repos and the skills to run. Each person writes their own, and
nothing in the overlay changes.

## Linux

Python 3 + GTK 3.

```sh
# Debian / Ubuntu
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-gtklayershell-0.1 gir1.2-ayatanaappindicator3-0.1
# Fedora
sudo dnf install python3-gobject gtk3 gtk-layer-shell libayatana-appindicator-gtk3
# Arch
sudo pacman -S python-gobject python-cairo gtk3 gtk-layer-shell libayatana-appindicator

python3 linux/work_overlay.py
```

Run it from a clone, or from `work-overlay-linux.tar.gz` of the latest release, which holds the
script and `clean-worktrees.sh`.

The token is read from `~/.claude/.credentials.json`.

- **X11**: the panel stays on top and on every workspace. Drag it to move it.
- **Wayland on KDE, Sway, Hyprland…**: the panel uses `gtk-layer-shell` and is pinned to the
  top-right corner. Change the margins with `margin_top` / `margin_right` in
  `~/.config/work-overlay/config.json`.
- **Wayland on GNOME**: GNOME does not support layer-shell. The panel opens as a normal window;
  keep it on top with Alt+Space → "Always on Top", or run it under XWayland with
  `GDK_BACKEND=x11 python3 linux/work_overlay.py`.

Right-click the panel to collapse it, refresh quotas or quit. **Affichage** in that menu switches to
**Tamia**, the chipmunk described above, **Shuby**, the cat, or **Telula**, the dog: a click shows the first session that waits on you, else the first one that
works (when it is in Herdr or VS Code, as for a click on the session), and otherwise opens the menu; a right-click always
opens the menu; drag it to move it (X11). It needs
`python3-gi-cairo` on Debian / Ubuntu or `python-cairo` on Arch; without it the entry is greyed out.
Tick **Lancer au démarrage** in that menu to start the overlay when you log in: it writes `~/.config/autostart/work-overlay.desktop`,
which runs this script with the same Python; untick it to remove the file. The menu also has **Derniers
artifacts**, **Lancer un skill**, **Nouvelle session…** (also the button under the quotas), **Dossier par défaut** and
**Ouvrir les sessions dans**, which work as on macOS (see above), with these differences:

- the skill opens in the first terminal found (`x-terminal-emulator`, `gnome-terminal`, `konsole`,
  `xfce4-terminal`, `kitty`, `alacritty`, `foot`, `xterm`). To pick another one, set `terminal` in
  `~/.config/work-overlay/config.json` to the command that runs a program, e.g.
  `"terminal": "wezterm start --"`;
- the weather city is set with **Météo…** in **Affichage** as on macOS, or in the same file,
  `"weather_city": "Biarritz"`, taken into account at the next refresh (every 2 hours) or when you pick a display again;
- the Linear key goes in the same file, `"linear_api_key": "lin_api_…"`, or in the
  `LINEAR_API_KEY` environment variable.
- routines are read from the same `~/.config/work-overlay/routines.json`, and the menu's
  **Routines** list refreshes within a minute of an edit.
- the pull request and context of each session show as on macOS; the PR notifications go through
  `notify-send` when it is installed (`libnotify-bin` on Debian / Ubuntu).
- clicking a session works for sessions in the herdr desktop app (it shows that session's terminal)
  and in VS Code (as on macOS). Sessions in another terminal or the desktop app are not clickable:
  Wayland does not let the overlay raise another app's window.

The **Garder l'écran allumé** button under the quotas keeps the display awake until you click it
again or quit the overlay. It asks the desktop through the `org.freedesktop.ScreenSaver` D-Bus
service (GNOME, KDE, Xfce, Cinnamon, MATE); a desktop without that service shows an error.

**Top bar**: when the AppIndicator library is installed, an icon shows the quotas next to it
(`10% · 69%`) and holds the same menu, plus show/hide. Ubuntu shows it out of the box; on stock GNOME,
install the "AppIndicator and KStatusNotifierItem Support" extension. KDE shows the icon and the menu
but not the text: the quotas are in its tooltip.

## Windows

Python 3.9+ from python.org or the Microsoft Store, no other dependency (Windows 10 or 11). It
follows Claude Code installed on Windows itself: sessions running inside WSL are not seen.

```powershell
pythonw windows\work_overlay.py
```

`pythonw` starts it without a console window. Run it from a clone, or from
`work-overlay-windows.tar.gz` of the latest release (`tar -xzf` unpacks it): keep the `windows`
and `linux` folders side by side, the Windows script loads the data code from the Linux one.

The token is read from `%USERPROFILE%\.claude\.credentials.json`.

Drag the panel to move it. The menu opens from the `⋯` button, a right-click on the panel or the
icon in the notification area; a click on that icon shows or hides the panel, and its tooltip holds
the quotas. Windows may keep the icon in the `^` overflow: drag it to the taskbar to pin it. The
menu has the same entries as on Linux, with these differences:

- **Clics à travers** lets clicks go through the panel to the window below. Untick it from the
  icon's menu.
- **Lancer au démarrage** writes a `WorkOverlay` value in the registry key
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`; untick it to remove the value.
- The pull request and context of each session show as on macOS (`gh` on the PATH), the PR
  notifications as balloons of the notification-area icon.
- There are no routines. **Nouvelle session…** (also the button under the quotas), **Dossier par
  défaut** and **Ouvrir les sessions dans** work as on macOS; herdr support on Windows is in beta on herdr's side.
- **Lancer un skill** in a terminal opens PowerShell (`pwsh` when installed, else Windows PowerShell). With
  Windows PowerShell 5.1, a `"` typed in the arguments does not reach the skill.
- **Nettoyer les worktrees…** needs Git for Windows: it runs `clean-worktrees.sh` in Git Bash.
- The stop button ends the session's process tree at once (`taskkill /T /F`): Windows has no
  gentler signal for a console program.
- A notification with a sound when a quota crosses 80 %, then 95 %. Windows shows it under
  "Python".
- The **Garder l'écran allumé** button under the quotas keeps the display awake until you click it
  again or quit the overlay (`SetThreadExecutionState`).
- The Linear key goes in `%APPDATA%\work-overlay\config.json`, `"linear_api_key": "lin_api_…"`,
  or in the `LINEAR_API_KEY` environment variable.

## Updates

Every push to `main` that changes `macos/`, `linux/`, `windows/` or `clean-worktrees.sh` runs
`.github/workflows/release.yml`. It picks the next version, builds the macOS app, packs the Linux
and Windows scripts, signs the three archives and publishes them as a GitHub release `vX.Y.Z` with
generated notes. The release creates the tag: no version is committed to the repository.

`release/next-version.sh` picks the version from the commits since the last tag. It raises the
patch number when every commit starts with `fix:` or with a type that adds no feature (`chore:`,
`docs:`, `ci:`, `test:`, `refactor:`, `style:`, `perf:`, `build:`), and the minor number otherwise.
Merge commits are ignored. For any other version, such as a new major, run the workflow by hand
from the Actions tab and type the version.

The app compares its version with the latest release and, after you confirm, downloads the archive
for its platform. It installs it only when the archive's Ed25519 signature matches the public key
built into the app and the archive holds the announced version. The macOS app replaces its own
bundle, wherever it is. The Linux script replaces itself and `clean-worktrees.sh`, the Windows
one also replaces its icon and the Linux script it loads, so in a clone those files change in your
working copy.

A build from the sources has the version `dev`: it does not check at launch, and the menu item
offers the latest release.

To publish releases from a fork, create your own key pair with `swift release/sign.swift keygen`,
put the public key in `updatePublicKey` (`macos/main.swift`) and `UPDATE_PUBLIC_KEY`
(`linux/work_overlay.py`), set `updateRepo` / `UPDATE_REPO`, and save the private key as the
`RELEASE_SIGNING_KEY` Actions secret. `release/package.sh 1.2.3` builds the same files locally in
`dist/`.

## Debug

Every version can print the current state to the terminal:

```sh
macos/WorkOverlay.app/Contents/MacOS/WorkOverlay --dump
python3 linux/work_overlay.py --dump
python windows\work_overlay.py --dump
```
