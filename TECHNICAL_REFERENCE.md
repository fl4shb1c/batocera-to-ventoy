# Batocera to Ventoy Image Builder: Technical Reference

**Script:** `batocera_to_img.py`, a single self-contained Python file
**Version:** 0.1
**Platform:** Linux, Python 3.6 or newer

This document describes how the script works inside: its process model, the build and editing pipelines, the rules it uses to decide what goes into an image, its safety measures, and every function and API endpoint. For a short how-to, see `USER_GUIDE.md`.

---

## Contents

1. [Purpose](#1-purpose)
2. [Requirements](#2-requirements)
3. [Starting the script](#3-starting-the-script)
4. [Architecture](#4-architecture)
5. [How an image is built](#5-how-an-image-is-built)
6. [Scanning SHARE](#6-scanning-share)
7. [The game model](#7-the-game-model)
8. [Choosing what goes in](#8-choosing-what-goes-in)
9. [Bezel folders](#9-bezel-folders)
10. [The Files step: PlanView](#10-the-files-step-planview)
11. [Image size and free space](#11-image-size-and-free-space)
12. [Destinations](#12-destinations)
13. [Editing an existing image](#13-editing-an-existing-image)
14. [Progress reporting](#14-progress-reporting)
15. [Remembered choices](#15-remembered-choices)
16. [Notifications](#16-notifications)
17. [The browser interface](#17-the-browser-interface)
18. [The terminal interface](#18-the-terminal-interface)
19. [Security and safety](#19-security-and-safety)
20. [Files the script reads and writes](#20-files-the-script-reads-and-writes)
21. [Function reference](#21-function-reference)
22. [Constants](#22-constants)
23. [Known limitations](#23-known-limitations)

---

## 1. Purpose

A Batocera USB drive has two partitions:

| Partition | Contents |
|---|---|
| **BATOCERA** | The read-only system: bootloaders, kernel, the compressed root filesystem. Usually FAT32. |
| **SHARE** | User data: `roms`, `saves`, `bios`, `system` (settings, `batocera.conf`), `decorations` (bezels), screenshots and so on. Usually ext4. |

The script turns such a drive into one `.img` file that Ventoy can boot. The image contains:

- an exact copy of the drive's boot area (everything from byte 0 to the end of BATOCERA), and
- a new, right-sized ext4 SHARE partition holding the data the user chose.

Batocera writes saves, settings and scraped artwork into SHARE inside the image, so changes persist between boots without any Ventoy persistence plugin.

The script also edits images it built (or any Batocera image): it can add and remove files, back up saves, sync saves with the original drive, and grow or shrink the image.

The source drive is only ever read. No device name (such as `/dev/sdb`) is assumed: drives are found by their partition labels.

---

## 2. Requirements

### Required tools

These are checked by `missing_tools()` at start-up:

| Package | Tools |
|---|---|
| util-linux | `lsblk`, `blkid`, `findmnt`, `sfdisk`, `losetup`, `mount`, `umount` |
| e2fsprogs | `mkfs.ext4`, `dumpe2fs`, `e2fsck`, `resize2fs` |
| rsync | `rsync` |

If any are missing, `install_plan()` works out the install commands for the package manager it finds:

- Supported managers: apt, dnf, yum, zypper, pacman, apk, xbps, eopkg and emerge.
- Image-based systems (Silverblue, Bazzite) get an `rpm-ostree install --apply-live` command.
- On NixOS it prints a `nix-shell` command instead of installing.
- On Alpine, `dumpe2fs` and `resize2fs` come from `e2fsprogs-extra`, which is added to the install command when either is missing.

The browser interface can run the install itself through pkexec. The terminal interface runs it through sudo or doas.

### Optional tools

| Tool | Used for |
|---|---|
| `pkexec` | Password prompts in the browser interface. Without it, the browser interface can't run builds or edits. |
| `sudo` or `doas` | Password prompts in the terminal interface. |
| `zenity`, `kdialog` or `yad` | Native file and folder choosers. If none is installed, the page shows a box to type a path. |
| `xdg-open`, `gio`, `sensible-browser` | Opening the page in the user's browser, and opening folders. |
| `notify-send` | Desktop notifications when long jobs finish. |
| `udisksctl` | Mounting SHARE without root, if it isn't mounted yet. |
| `update-desktop-database` | Refreshing the app menu after adding the launcher. |
| A terminal emulator | Fallback when no browser can be opened (see `launch_in_terminal()`). |

### Hardware assumptions

- Source disks must use 512-byte logical sectors (`check_sector_size()`).
- The destination filesystem must not be FAT32, because FAT32 can't hold files over 4 GB.

---

## 3. Starting the script

```
python3 batocera_to_img.py [options]
```

| Option | Meaning |
|---|---|
| *(none)* | Browser interface if a desktop is available (`DISPLAY` or `WAYLAND_DISPLAY`), otherwise the terminal interface. |
| `--gui` | Force the browser interface. |
| `--terminal`, `--tui` | Force the terminal interface. |
| `-o`, `--output PATH` | Where to save the image (terminal interface). |
| `--disk /dev/sdX` | Which Batocera drive to use (terminal interface). |
| `--from-image FILE` | Advanced: read from a Batocera `.img` instead of a drive. Needs root. |
| `--no-colour`, `--no-color` | Plain text output. `NO_COLOR` and `TERM=dumb` are also respected. |

Hidden options (used internally or for testing):

| Option | Meaning |
|---|---|
| `--worker` | Run as the root build worker (section 4). |
| `--editor` | Run as the root image editor (section 4). |
| `--session` | Run as the browser version's root session (section 4). |
| `--build-now` | The terminal version restarted itself as root to build: skip the first menu. |
| `--port N` | Fixed port for the local web server (default: a random free port). |
| `--no-browser` | Don't open a browser; just print the link. |
| `--allow-root-gui` | Allow the browser interface to run as root. |

### How `main()` decides what to run

1. `--worker`, `--editor` or `--session`: run that role and exit.
2. Otherwise choose the browser or terminal interface from the options and whether a display is available.
3. The browser interface refuses to run as root unless `--allow-root-gui` is given. It falls back to the terminal interface with an explanation, because the page should run as the user and ask for a password only when needed.
4. If stdin isn't a terminal (for example the script was double-clicked) and the terminal interface was chosen, it tries to open a terminal emulator running `--terminal`.

---

## 4. Architecture

### Process model

The script runs as up to four cooperating processes, all from the same file:

```
 ┌─────────────────────────────┐        JSON lines over stdin/stdout
 │ Front end (runs as the user)│ ─────────────────────────────────────┐
 │  (browser version: the page │   in the browser version, drive work │
 │   and HTTP server; drive    │   is forwarded to a --session (root) │
 │   work goes to --session)   │   that starts --worker / --editor    │
 │  • browser UI: WebApp +     │                                      │
 │    local HTTP server        │   pkexec / sudo / doas               ▼
 │  • or terminal UI           │ ──────────────────────▶ ┌──────────────────────────┐
 └─────────────────────────────┘                         │ --worker  (root)         │
                                                         │ builds one image, exits  │
                                                         └──────────────────────────┘
                                                         ┌──────────────────────────┐
                                                         │ --editor  (root)         │
                                                         │ one editing session:     │
                                                         │ many requests, one       │
                                                         │ password prompt          │
                                                         └──────────────────────────┘
```

- **The front end** scans SHARE, collects the user's choices and computes a *plan*. Reading the drive is done as root, so every file is seen (section 19):
  - **Browser version:** the page, the HTTP server, file choosers, notifications and the browser itself run as the user. When the user chooses a drive (after the privacy warning, section 17), `api_session` starts a **root session** (`--session`, class `RootSession`) with one pkexec prompt. From then on, every API request except those in `USER_SIDE` (`init`, `install`, `launcher`, `pick_paths`, `pick_folder`, `open_folder`, `ping`, `quit`, `find_images`, `session`) is forwarded to it (`WebApp.dispatch`). The session is a second `WebApp` running as root (`session_main`), so the scan, Files step, build and checks all run there, and the worker and editor start from it without asking again.
  - **Terminal version:** choosing **Build** restarts the whole terminal version as root with sudo or doas (`tui_elevate`, `--build-now`), after explaining why.
- **The worker** (`worker_main`, class `Worker`) receives the plan as one JSON line on stdin. It reports progress as JSON events on stdout, and stops cleanly when it reads `cancel` or when stdin closes. Front-end class: `WorkerRun`.
- **The editor** (`editor_main`, class `Editor`) receives `{"image", "uid", "gid"}`, attaches the image's SHARE partition and then serves requests until it's told to close. Front-end class: `EditorRun`.

Privilege elevation is done by `elevate_prefix()`: `pkexec` in the browser interface, `sudo` or `doas` in the terminal. The password is asked once for a build session (and once for an editing session started without one). The script never sees, stores or caches it.

### Root session protocol

**Front end → session:** one opening line `{"uid", "gid", "from_image"}`, then `{"id", "name", "data"}` per API request, answered concurrently (one thread each). `_status` reports `{"building", "editor"}`, used by the idle shutdown and quit checks; `_quit` cancels anything running, closes an open image, releases every mount and exits.

**Session → front end:** `{"t": "ready"}` once running (anything else means the password prompt was cancelled), then `{"id", "result"}` per request (`{"id", "lookup": true}` for an unknown name). If the front end goes away, the session cleans up and exits. Ctrl+C in the user's terminal is handled by the front end, which closes the session cleanly.

While running as root for the user, the session still acts as them where it matters: notifications are sent to their desktop as them (`runuser` with their session bus); folders created in their home, such as `~/.config`, are given to them (`makedirs_as_user`); and the image, reports and remembered choices belong to them.

### Worker protocol

**Front end → worker:** the plan JSON, then optionally the line `cancel`. A plan with `"mode": "verify"` only checks an existing image against the drive (`Worker.verify_only`).

**Worker → front end:** one JSON object per line, with a type in `t`:

| `t` | Fields | Meaning |
|---|---|---|
| `stage` | `n`, `of`, `text` | A new numbered stage started. |
| `progress` | `done`, `total`, `pct`, `rate`, `files` | Bytes done; `pct` means the numbers are a percentage scale; `rate` is bytes/s; `files` is `[copied, total]`. |
| `note` | `text` | Status text within a stage. |
| `info` | `level` (`ok`/`warn`), `text` | A log line. |
| `done` | `path`, `size`, `verify`, `issues`, `stats` | Finished. `verify` holds the copy-check result if one was run; `issues` lists every problem (section 5); `stats` has `files`, `bytes`, `seconds` and `fsck` (whether the filesystem check passed). |
| `verified` | `verify` | Check-only mode (`"mode": "verify"` in the plan) finished. |
| `copy_failed` | `local`, `final`, `text`, `size`, `size_h`, `cancelled`, plus the build's `verify`, `issues` and `stats` | A locally built image couldn't be copied to the drive (or the copy was stopped). The local image is kept; nothing unfinished is left on the drive. |
| `copied` | `path`, `size` | Copy-only mode (`"mode": "copy"`) finished. |
| `cancelled` | `removed` | Stopped by the user. `removed` is true if the unfinished image was deleted. |
| `error` | `text`, `removed` | Failed. Everything mounted is cleaned up first. |

If the process ends without a final event and exits with code 1, 126 or 127 and no traceback, `WorkerRun.events()` reports that the password prompt was cancelled.

### Editor protocol

**Front end → editor:** one opening request, then `{"op": ..., "id": n, ...}` per request. `{"op": "cancel"}` stops the running copy.

**Editor → front end:**

| `t` | Meaning |
|---|---|
| `ready` | The image is open; `info` holds its details. |
| `error` | Opening failed. |
| `stage` | Status text for request `id`. |
| `progress` | `done`, `total`, `rate`, `files` for request `id`. |
| `reply` | `ok: true` with `result`, or `ok: false` with `error`. |
| `closed` | The session ended. |

Supported ops: `list`, `info`, `delete`, `mkdir`, `add`, `extract`, `search`, `resize_info`, `resize`, `backup`, `sync_preview`, `sync` and `close`. If stdin closes (the window went away), the editor closes the image cleanly.

---

## 5. How an image is built

### The plan

`make_plan()` produces a JSON-serialisable dict that the worker follows:

| Key | Content |
|---|---|
| `source` | `Source.worker_spec()`: the boot disk or image and its partition geometry, and how to open SHARE (`dev`, `dir` or `image`). |
| `share_start` | Sector where the new SHARE partition starts. |
| `output` | Destination `.img` path. |
| `size`, `inodes` | Image size in bytes and the inode count for mkfs (from `layout()`). |
| `filters` | rsync include/exclude rules for pass 1. |
| `files_from` | Files copied one by one in pass 2: picked games' files, files whole systems' game lists point to outside their folders, and Files-step ticks. |
| `gamelists` | `{path: xml text}`: trimmed `gamelist.xml` files for partly included systems. |
| `collections`, `collections_dropped` | Trimmed collection files to write, and how many were left out. |
| `adds`, `add_bytes` | Files and folders to copy in from the computer. |
| `pass1_bytes`, `pass2_bytes` | Byte totals, for the progress bar. |
| `owner` | `[uid, gid]` of the real user, so the image is given back to them. |
| `verify` | Whether to read every file back afterwards. |

### Worker stages (`Worker.build`)

1. **Preparing the Batocera drive.**
   - Refuses unless running as root, and unless the output ends in `.img` and isn't under `/dev`.
   - Unmounts the BATOCERA partition (`unmount_all`).
   - Opens SHARE read-only (`open_share`): a mounted folder is used as it is; a partition is unmounted and mounted read-only in a temp folder; an image is loop-attached read-only.
2. **Copying the BATOCERA system partition into the image file.** The stage names, notes and log lines name the image file (for example "Creating the SHARE partition inside batocera.img"), and a log line says everything is written into that ordinary file, so nobody thinks the drive it's saved on is being repartitioned. `copy_boot` copies bytes `0 … share_start × 512` of the source disk or image into the output: the partition table, bootloader and BATOCERA partition, exactly as they are. While this runs, the output is registered as an unfinished image, so it's deleted if the build fails or is cancelled.
3. **Creating the SHARE partition inside the image file.**
   - `extend` grows the file to its final size. On filesystems that store empty space for free (ext4, btrfs, xfs: `sparse_ok()` probes the folder with a 32 MiB test file), that's an instant `truncate`. On filesystems that can't (exFAT, a Ventoy drive's usual format, and FAT), the empty space is written out here as zeros with a real progress bar, speed and size. Otherwise `mkfs` would trigger the same writing invisibly and the build would look stuck.
   - `partition` reads the copied table with `sfdisk -d`. It keeps everything up to BATOCERA, drops later partitions, and writes SHARE starting at `share_start` filling the rest of the image. GPT and MBR labels are both handled; partition wiping is turned off where `sfdisk` supports it.
   - `mkfs` formats it as ext4 with label `SHARE`, `-m 0` (no reserved blocks) and the planned inode count. If the source SHARE is ext4, it reuses that filesystem's UUID, feature list and inode size, so Batocera sees the same filesystem identity. If the host's e2fsprogs is too old for those features, it falls back to standard settings with a warning.
   - To format and fill SHARE, the partition's byte range inside the image file is attached as a **loop device** (`Mounts.loop`: `losetup --offset --sizelimit`). A loop device is a temporary, virtual block device backed by the file: nothing is written to the partition table of the drive the image is saved on, and it disappears when it's detached. While attached it's hidden from the desktop (`DesktopHide`, see section 19).
4. **Copying games, saves and settings.**
   - A dry run (`dry_run_files`) counts the files, for the "X of Y files" display.
   - Pass 1: `rsync -aH --numeric-ids` (`-aHAX` when the source filesystem supports ACLs and xattrs) with `plan.filters`.
   - Pass 2: `rsync --from0 --files-from` for `plan.files_from`.
   - Trimmed `gamelist.xml` files are written over the copied originals.
   - Trimmed collection `.cfg` files are written over the copied originals (only where the file was copied).
   - Additions from the computer are copied with `rsync -rlt`. They're placed with `safe_join`, so nothing lands outside SHARE. An addition that's gone or unreadable is skipped and listed as a problem.
5. **Checking the copy against your drive** (optional, `verify`): every regular file in the new SHARE is compared byte for byte with its source. Page caches are dropped first (`/proc/sys/vm/drop_caches` and `posix_fadvise`), so the check reads what is really on disk. Trimmed game lists and collections are skipped, because they differ on purpose.
6. **Checking the new image:** the image's SHARE is unmounted, `e2fsck -f -n` runs with a progress bar, the output is `chown`ed to the user, and all mounts and loop devices are released. Problems found by the check are listed as errors.

### Building on this computer first (USB and Ventoy drives)

When the destination is on a USB or removable drive, or on a Ventoy drive, the Free space step (and the terminal, `tui_write_mode`) offers two ways to write it:

- **Build on this computer, then copy it to the drive** (recommended when there's room). The image is built in `~/.cache/batocera-to-ventoy/builds/` (`local_build_dir()`), where empty space costs nothing, so the space needed is about the size of what's copied (`local_room()`). The worker then copies the finished image to the drive (`Worker.copy_image`) as one sequential write, with progress. With **Check the copy afterwards** ticked, the copy on the drive is also read back and compared with the local image.
- **Build directly on the drive.** No space is needed on this computer. It's usually slower on USB drives, which handle the thousands of small writes of a build slowly.

The plan carries `output` (the local path) and `final` (the destination); the worker adds one or two stages ("Copying the image to the drive", "Checking the image on the drive").

**Safe copying.** The copy goes to `<image>.partial` and is renamed only when complete, so an existing image on the drive is replaced only by a finished, checked copy. If there isn't room for both (`room_for()` with the old image's space counted), the old image is deleted first, with a log line; the finished image is still on this computer then, so a failed copy can be tried again. A `.partial` left by an interrupted copy is removed before starting. Copying to a filesystem that stores empty space for free skips all-zero chunks. A failed or stopped copy deletes the `.partial` file, so nothing unfinished is left on the drive.

**Nothing left behind unnoticed.**

- After the local build, a sidecar `<image>.json` records where the image is meant to go (`write_sidecar`). A successful copy removes both files (`remove_local_build`).
- If the copy fails or is stopped, the worker reports `copy_failed` and the local image is kept. The page offers **Try copying again** (`api_copy_local`, which runs the worker in copy-only mode: `Worker.copy_only`), **Keep it for now** and **Delete it** (`api_delete_local`). The terminal offers the same (`tui_copy_failed`).
- A retry after a failed copy shows the full Done page and summary, because the build's results travel with `copy_failed` and are kept (`WebApp.pending_copy`).
- Whenever the welcome page opens (and when the terminal version starts), any image still in the local build folder is listed (`local_builds()`, `showLeftovers`, `tui_leftovers`), with buttons to copy it to its drive or delete it. An image without a sidecar is an unfinished build (for example after a crash) and can only be deleted.
- Only images directly inside the local build folder can be copied or deleted this way (`in_local_builds()`).

### When something can't be read or copied

A build doesn't throw the whole image away because of a few files. Problems are collected as a list of `issue()` entries, each with a level (`error`: something is missing or wrong in the image; `warn`: worth knowing), the stage it happened in, a message, and optional detail (rsync's or e2fsck's own words).

| Where | What's caught |
|---|---|
| Before copying (`known_problems`) | Folders and files the scan couldn't read (`scan["unreadable"]`, from `os.walk` errors and failed `lstat` calls). Game lists that can't be parsed: a warning for a system included in full (its folder is copied, but outside artwork can't be found), and an error for a system with single games picked (no trimmed game list can be written, so Batocera shows those games by file name). These are shown on the review page before building, and carried into the plan (`plan["issues"]`). |
| Copying (`Worker.rsync_problems`) | rsync exit codes 23 (some files couldn't be read or copied) and 24 (files vanished during the copy) are no longer fatal. Each error line becomes an issue with a path relative to SHARE: unreadable or missing files and vanished files are errors; files copied without all their permissions, dates or attributes are warnings. Other rsync codes (disk full, a crash) still stop the build. |
| Writing | A trimmed game list or collection that can't be written. |
| Additions | A file or folder from the computer that's gone or unreadable. |
| Checks | Copy-check mismatches and unreadable files (`verify_issues`), and filesystem-check problems. |

The first 30 problems also appear live in the build log.

### The Done page and the build report

`report_context()` records what was chosen (before the build starts), and `build_report()` combines it with the worker's result:

- **Status:** `ok` (green: everything went as expected), `warn` (orange: built, with things worth checking) or `bad` (red: built, but problems need attention), with a headline.
- **Problems:** every issue, grouped by stage, with details. The page expands the list automatically when there are 8 or fewer, and shows up to 300 per stage.
- **What went into the image:** the image (path, size, free space, source, time taken, files copied), systems included in full, systems left out, single games, trimmed game lists and collections, artwork from game lists outside system folders, Files-step changes, bezel folders, and the checks.
- **Save report…:** the whole report as a plain-text file (`<image name>-report.txt`), downloaded by the browser. The terminal offers to save it next to the image, with yes as the default answer when there were problems.
- **Check the copy later:** if the copy check was left unticked, the Done page (and the terminal) offers it. It runs the worker in check-only mode (`api_verify_image`, `Worker.verify_only`), which opens the drive's SHARE and the image's SHARE read-only and compares every file. The summary is then rebuilt with the result. The Batocera drive has to stay plugged in for this.

The copy check counts trimmed game lists and collections separately (`written`), because they're made for the image and can't be compared; the summary says so (`written_note`).

### rsync rules for pass 1 (`rsync_filters`)

rsync uses the first rule that matches, so the order matters:

1. `--exclude=/lost+found`
2. Excludes for each Files-step untick and each collection left out (these come first; added by `make_plan`).
3. Includes for each included system's bezel folder: `/<bezel folder>/<system>/***`.
4. Excludes for the bezel folders of systems that aren't included.
5. Includes for each included system: `/roms/<system>/***`.
6. `--include=/roms/*` and `--include=/roms/**/` (files at the top of `roms`, and every folder, so Batocera's folder layout is kept), then `--exclude=/roms/**`.

Everything outside `roms` and the bezel folders (saves, bios, system, themes, screenshots and so on) is always copied.

### Why the original drive must be unplugged

The image's partitions carry the same labels as the original drive (and, for ext4, the same SHARE UUID). With both connected, Batocera could mount the wrong SHARE. The done page and the terminal both tell the user to unplug the original before booting the image.

---

## 6. Scanning SHARE

`scan_share(root, progress)` walks SHARE once. Links are recorded but not followed, and `lost+found` is skipped. It returns a dict:

| Key | Content |
|---|---|
| `roms` | Per system folder: `bytes`, `files`, `dirs`, `games` (file count), `index` (`{relative path: size}`), `dirset` (subfolders). |
| `other_bytes`, `other_count` | Everything outside `roms` and bezel folders. |
| `user_bytes` | Bytes in `saves`, `screenshots` and `recordings`. |
| `rootfile_bytes`, `rootfile_count` | Files directly in `roms/`. |
| `extras` | Per bezel folder, per system: `bytes`, `count`, `index`. |
| `saves`, `save_bytes` | Per system (lower case): save file list and total bytes. |
| `per_system`, `bezel_info` | Output of `find_bezel_folders()`. |
| `batocera` | Version from `system/data.version` (for example `43.1`). |
| `root`, `seen` | The SHARE path and the number of entries scanned. |
| `_idx`, `_titles` | Caches for `SystemIndex` and `system_titles()`. |

---

## 7. The game model

### Grouping files into games (`SystemIndex`)

A *game* (a "title") is a group of files that belong together. `SystemIndex` builds the lookup tables for one ROM folder, and `game_key()` gives each file its group:

- **Game folders.** A folder with an extension (such as `Game.ps3`) is one game, with everything inside it.
- **Discs and tracks.** `title_stem()` removes markers like `(Disc 2)`, `(CD 1)`, `(Track 01)`, `(Side B)` and `(Disc 1 of 2)`, and collapses repeated spaces. So `Game (USA) (Disc 1).chd` and `Game (USA) (Disc 2).chd` are one game.
- **Playlists.** Every file an `.m3u` lists joins the playlist's group, however the discs are named.
- **CHD folders.** MAME keeps disc images in a folder named after the game (`kinst/kinst.chd` beside `kinst.zip`); those files join the game's group.
- **Not games.** Artwork and videos (`is_media()`), anything in a media folder (`images`, `videos`, `downloaded_images` and others), `.xml` and `.cfg` files, `gamelist.xml`, `_info.txt` and hidden files.
- **PICO-8.** Carts are `.png` files. They count as games unless they're in a media folder (`ROM_MEDIA_EXT`).

`title_count()` gives the number of games shown for each system.

### Files a game needs (`collect_game_files`)

For one game, all of these are collected (as paths from SHARE's root):

- the game file, and every other file in its group (other discs, tracks, playlist);
- files with the same name stem in the same folder (for example `Game.cue` and `Game.bin`), and a same-named folder's contents;
- files referenced by `.cue`, `.gdi` and `.m3u` files, followed recursively (`linked_files()`);
- artwork, videos, manuals and other media listed in the game's `gamelist.xml` entry, in whatever folder each path points to. `downloaded_images` is only the usual place, not an assumption. Paths can be relative to the system folder (`./…`, `../…`) or absolute (`/userdata/…`, meaning SHARE). Files in another ROM folder (such as `roms/media/snes/`) are added too; files outside `roms` are always copied anyway; paths outside SHARE are ignored;
- artwork named `<stem>-<something>` (Batocera's scraped media naming);
- the game's bezels in each per-system bezel folder;
- **arcade systems only:** BIOS and device files from the game's own folder (or the top of the system folder if the game's folder has none), and possible parent sets (a file in the same folder whose name is a prefix of the game's name and that has the same extension).

### Arcade BIOS detection (`SystemIndex.bios_files`)

In one folder, the BIOS files are:

- archives with a known BIOS name (`ARCADE_BIOS`, such as `neogeo`, `pgm`, `naomi`, `stvbios`), and
- archives that have no entry in the system's `gamelist.xml`, because scrapers don't list BIOS files. This only applies if there are 40 or fewer such archives; more than that suggests unscraped games rather than BIOS files.

Arcade set dependencies can't be worked out fully from files alone, so arcade systems carry a warning (`ARCADE_WARNING`) in both interfaces.

### Titles per system (`system_titles`)

One entry per game, cached in `scan["_titles"]`:

```
{key: "system|groupkey", system, path, paths, name, fav, files, bytes, size}
```

The display name comes from `gamelist.xml` where there is one, otherwise from the file name, with disc markers removed. When no file in a group is listed in the game list, the representative file is chosen in this order: `.m3u`, `.cue`, `.gdi`, `.ccd`, `.toc`, `.mds`, `.cdi`, `.chd`, `.iso`, then any other.

---

## 8. Choosing what goes in

### Whole systems

A ticked system on the Systems step is copied in full, with its bezels. An unticked system keeps an empty ROM folder in the image, so Batocera's layout stays the same.

A whole system's `gamelist.xml` is also followed (`gamelist_refs()`). Every `<game>` and `<folder>` entry's artwork, videos, manuals and other media are resolved wherever they point (`media_refs()`, `resolve_ref()`). Files outside the system's own folder are added one by one in pass 2, for example artwork kept in `roms/media/snes/`. Only the referenced files come in, not the rest of that folder. Files the folder rules copy anyway (inside an included system, or outside `roms` and the bezel folders) aren't added twice (`pass1_copies()`, `extra_files()`). The Files step tags these files **listed in a gamelist.xml**.

### Individual games (the per-system picker)

For an unticked system, the user can pick single games. Their files (including artwork found from `gamelist.xml`, see section 7) go into pass 2, and the system gets a trimmed `gamelist.xml` (`build_gamelists()`) containing only those games and the `<folder>` entries above them. The original game list's root element and attributes are kept.

### Extras: favourites, collections and saved games (`find_candidates`)

The Extras step offers games from every system, in three sections:

| Section | Source |
|---|---|
| Favourites | `<favorite>true</favorite>` in `gamelist.xml`. |
| Collections | Lines in `system/configs/emulationstation/collections/*.cfg` (`read_collections()`). |
| Saved games | Files in `saves/<system>/` matched to a game by name prefix (`match_save()`). |

Saves are split by `classify_saves()` into save states that have a `.png` screenshot (what Batocera's save menu shows) and other save files such as `.srm`. The page labels games with only the latter as "In-game save only".

Games from systems that are already fully included are marked `whole` and shown ticked and locked. Entries for the same title (for example two discs that each have a save) are merged into one game.

### Collections

Collections must only list games that are in the image. `collections_plan()` and `trim_collections()` decide what happens to each `.cfg` file:

- A collection whose games are all in the image is copied unchanged.
- Lines for games that aren't in the image are removed, and the trimmed text is written over the copy.
- A collection left with no games is left out of the image entirely.
- Blank lines, comments and lines that don't point into `roms/` are always kept.
- A collection file the user ticked themselves on the Files step is copied exactly as it is.

---

## 9. Bezel folders

Bezel folders are not hard-coded. `find_bezel_folders()` reads `system/batocera.conf`:

- `global.bezel=<set>`, `<system>.bezel=<set>` and per-game keys like `snes["Game.zip"].bezel=<set>` name decoration sets (values `none` and `auto` are ignored).
- Each set is a folder in `decorations/`. Batocera keeps a set's per-game bezels in `<set>/games/<system>/`, so that folder is used if it exists.
- Otherwise the set is searched breadth first, up to 4 levels deep, for the first folder named after a game system. That folder's parent becomes the per-system bezel folder.
- Sets on the drive that `batocera.conf` doesn't mention are included too, if they use the standard `games/` layout.
- Sets that aren't on the drive (Batocera's built-in ones) are listed but have nothing to copy.

Each system's bezel subfolder is copied only if that system is included. For picked games, only that game's bezels go in.

---

## 10. The Files step: PlanView

`PlanView` answers "will this path be in the image?" using the same rules as the copy, then applies the user's changes:

- **overrides:** `{relative path: true | false}` for anything ticked or unticked. An override applies to everything below it, unless a deeper override says otherwise (`override_for()`).
- **adds:** `[{src, dest}]`: files or folders from the computer, and the SHARE folder to copy them into.

### Key methods

| Method | Returns |
|---|---|
| `planned(rel, is_dir)` | What the earlier steps alone would do with this path. |
| `effective(rel, is_dir)` | `planned()` with the overrides applied. |
| `dir_state(rel)` | The state of a folder (see below). |
| `listing(rel)` | One folder's entries with their states, plus additions destined for it. |
| `search(q)` | Up to 300 matches anywhere on SHARE (at least 2 characters). |
| `changes()` | Extra excludes, the full pass-2 file list, size and file-count changes, and addition totals (cached). |

### Folder states

| State | Meaning | Shown as |
|---|---|---|
| `in` | Everything in it goes in. | ✔ going in (green) |
| `partial` | Some of it goes in. | ◐ partly (orange dash) |
| `out` | Nothing goes in. | ✖ left out (greyed) |
| `empty` | Only the empty folder is created, to keep Batocera's layout (for example an unticked system's ROM folder with no picked games). | ○ folder only (greyed) |

Files copied because a picked game needs them are tagged **picked game**; files copied because an included system's `gamelist.xml` points to them from outside its folder are tagged **listed in a gamelist.xml**. Rows changed by the user, or containing changes, get an orange edge. When an `empty` folder is ticked, it's treated as previously "out", so ticking it brings everything in.

---

## 11. Image size and free space

### Size (`layout`)

```
data   = (bytes to copy + files × 4096) × 1.10 + free space (GB) + 512 MiB
size   = boot area + data, rounded up to a whole MiB, + 2 MiB
inodes = max(files × 2 + 100 000, data ÷ 65 536)
```

`estimate()` adds the Files-step changes (`PlanView.changes()`) to the bytes and file count before calling `layout()`.

### Recommended free space (`recommend_space`)

The recommendation is based on what the image needs, not on how big its games are:

| Part | Amount |
|---|---|
| Working room: logs, caches, temporary files, theme and artwork downloads | 1 GB |
| Room for the included systems' existing saves to double | the size of those saves |
| Room for screenshots and recordings to grow by a quarter | a quarter of their size |
| Room to update Batocera from inside the image (`update_room`) | 110% of the boot files in `BATOCERA/boot` if readable, else 3 GB; nothing if `updates.enabled=0` in `batocera.conf` |
| Big saves and shader caches (ps3, ps4, switch, wiiu, xbox360, windows, pc) | 10 GB if any are included |
| Large memory cards or save states (ps2, gamecube, wii, psp, 3ds, psvita, xbox, dreamcast, saturn, naomi2) | 2 GB if any are included |

The total is rounded up to whole GB, ignoring anything less than 0.1 GB over a whole number, with a minimum of 2 GB. The page shows each part, and warns in orange that downloading artwork or adding games inside Batocera needs space on top of this. Free space can be changed later with **Resize image**.

---

## 12. Destinations

`destinations()` offers:

- connected Ventoy data partitions (detected by a `VTOYEFI` partition on the same disk, a `ventoy` label, or a `ventoy/ventoy.json` file), including filesystems on a whole device;
- a `Ventoy` folder in the home folder (`home_ventoy()`, `~/Ventoy`), created when an image is first built there;
- other mounted drives under `/run/media`, `/media` or `/mnt`, except the Batocera drive itself, partitions labelled BATOCERA, SHARE or VTOYEFI, and FAT drives.

**The default folder** (`default_folder()`, `api_default_folder`) is, in order:

1. the folder used last time (from remembered choices), if it's available now: it exists, or it's an ordinary folder that will be created;
2. otherwise a connected Ventoy drive;
3. otherwise `~/Ventoy`.

It's never a drive that isn't plugged in. If last time's folder was on such a drive, a small note says so, and the user can carry on straight away.

While the Free space step is open (however it's reached, Back included), the page polls `drives_now` every 4 seconds, keeping each place's free space current, so a drive plugged in appears in the list (a Ventoy drive at the top, marked recommended). While the chosen location doesn't fit the image, or its drive isn't connected, the estimate is also re-checked on every poll, so freeing space or plugging the drive in is noticed without going back. **🔄 Refresh** (`spaceRecheck`) does the same on demand, as when the page opens, and keeps the chosen folder.

A folder that doesn't exist yet is fine: it's created when the image is built (`makedirs_as_user`), and the page says so. The same goes for folders to copy out of an image into, and for backup folders. There's one exception, `missing_drive()`. A folder where drives are mounted (`/run/media/<user>/<drive>/…`, `/media/…`, `/mnt/…`) whose drive isn't mounted is never created: `/run` is in memory, so an image written there would fill the RAM, a folder under `/media` or `/mnt` would land on the system drive, and the real drive would then be mounted somewhere else. Instead the page shows a calm note that the drive isn't connected (`DriveMissing`, sent as `dest_wait`). It keeps checking every few seconds while it waits, and carries on as soon as the drive is mounted. This only happens when such a path is typed or picked: the default folder never points at a missing drive. Folders under `/run`, `/proc`, `/sys` and `/dev` are refused.

`check_destination()` rejects:

- a drive that isn't connected, as above, and system folders;
- the source image itself;
- anywhere on the Batocera drive, on its SHARE partition, or inside the SHARE folder;
- FAT32 filesystems.

A missing `.img` extension is added, and a folder path becomes `<folder>/batocera.img`. An existing file is only replaced if the user ticks **Replace it** (or confirms in the terminal).

### Free space, and replacing an image of the same name

One rule decides whether an image fits, everywhere: `room_for(free, size, old)` is `free + old >= size + SPACE_MARGIN` (64 MiB). `old` is the space the existing image of the same name takes on its drive (`file_bytes()`: its allocated blocks, so a sparse image counts only what it really uses), and it counts only when that image is being replaced.

- **`api_estimate`** returns `fits_keep` (as a new file), `fits_replace` (replacing the existing image), how much more each needs (`short_keep_h`, `short_replace_h`), the old image's size (`dest.old_bytes`, `dest.old_h`) and `replace_notes`: for each write mode, what happens to the old image. `fits` follows **Replace it**.
- **The page** (`renderDest`) recomputes `fits` straight away when **Replace it** is ticked or unticked. `S.replaceFit` remembers a fit that depended on replacing, so if **Replace it** is unticked, or the name or folder changes, the not-enough-space message says that the earlier fit came from replacing that image (and how much it freed). Every not-enough-space message ends with **To make it fit:**, a list of what would help: tick **Replace it** or go back to the previous name (when that applies), choose less free space, choose another location, or free up space on the drive (the page notices by itself while the step is shown, or **🔄 Refresh**). The **Replace it** box and the review page say what happens to the old image in the chosen write mode.
- **What happens to the old image.** Built directly on the drive, it's deleted when the build starts (`Worker.build`). Built on this computer first, it stays until the new copy is complete and renamed over it, or, when there isn't room for both, it's deleted just before copying (`Worker.copy_image`).
- **`api_build`** refuses a build that doesn't fit by the same rule, using the plan's exact size. The terminal's `tui_space` reads the free space again on every try, so space freed meanwhile counts. It shows the space freed by replacing, warns when it fits only because of that, suggests choosing less free space or freeing space on the drive and entering the amount again, and prints the replace note after the write mode is chosen.

---

## 13. Editing an existing image

### Opening

The front end checks that the file has a SHARE partition (`find_share_partition()`) before asking for a password, when the user's account can read the file; otherwise the editor checks it as root. Images owned by other accounts can be opened. The root editor then:

- refuses if the image is already attached as a loop device;
- loop-attaches SHARE at its offset and mounts it read-write.

Once open, the Edit page (and the terminal) shows a short reminder that the image holds the Batocera settings, such as saved Wi-Fi passwords, service logins and paired devices, and how to remove them by booting the image (`EDIT_PRIVACY_NOTE`). It doesn't block anything.

`info()` reports the Batocera version, free and total space inside, the image file size, and free space on the drive holding it. The front end adds `storage_of()`. On a USB drive, it explains that big jobs are quicker on a local copy, which the user makes themselves before opening it with the script.

### Operations

| Op | What it does |
|---|---|
| `list` | One folder's entries (links shown, never followed). |
| `search` | Up to 300 matches anywhere in the image. |
| `mkdir` | Create a folder. |
| `delete` | Delete files or folders (folders with everything in them). |
| `add` | Copy files or folders in with `rsync -rlt`, after checking there's enough free space. |
| `extract` | Copy out to any folder (created if needed, unless its drive isn't connected); the copies are given to the user, and private files keep their restrictive permissions. |
| `backup` | Zip `saves/` into the backup folder, then read the zip back (`zip_folder`). |
| `sync_preview`, `sync` | Compare and sync saves with a Batocera drive (see below). |
| `resize_info`, `resize` | Report or change the free space (see below). |
| `close` | Unmount, run `e2fsck -f -n`, detach, and report the check result. |

The browser interface offers a saves backup before shrinking an image or deleting anything under `saves/`. If a backup was already made in this session, it asks for a plain confirmation instead.

### Resizing (`op_resize`)

The user chooses the free space they want (at least 0.5 GB). Resizing needs SHARE to be the last partition.

1. Convert the wanted change in free space into a new filesystem size. The change is divided by `1 − overhead()`, because block groups bring their own inode tables, bitmaps and reserved blocks. Changes under 32 MiB are skipped.
2. For growing, check there's room on the host drive.
3. Unmount, re-attach, and run `e2fsck -f -p`. Exit codes of 4 or more abort with nothing changed.
4. **Shrinking:** clamp the target to `resize2fs -P` plus 2%, then `resize2fs` down.
5. Resize the file (`truncate`) to `SHARE start + new size + 1 MiB` (room for a GPT backup table), and rewrite the partition table with SHARE filling the rest. If this fails, the old size and table are put back.
6. Re-attach and run `resize2fs` to fit the filesystem to the partition.
7. Remount, whatever happened.

### Syncing saves (`op_sync`)

Saves are synced between the image's `saves/` and a connected Batocera drive's SHARE. The drive can be given as a partition or as a folder. A drive this app mounted read-only earlier is released first.

- **Preview** (`sync_dry`): `rsync -rltu -n --modify-window=1` in each direction lists new files, and files that would replace an older copy (with dates and sizes).
- **Directions:** both ways (each save's newest copy wins), image to drive, or drive to image.
- **Nothing is ever deleted.** A save deleted on one side comes back from the other.
- **Replaced files are kept:** each pass runs with `--backup --backup-dir`, so every file overwritten is moved into `<backup folder>/Saves sync <date time>/replaced on the drive` or `…/replaced in the image`.
- **Optional full backup first:** both saves folders are zipped and read back before anything changes. Without it, the user is warned and asked to confirm.
- **Space checks** for the copies and the backup happen before anything changes.
- The sync folder is given to the user. It's removed if it ended up empty.

---

## 14. Progress reporting

| Piece | Purpose |
|---|---|
| `rsync_live_args()` | Adds `--outbuf=N` (where rsync supports it) so output isn't delivered in bursts, and `--out-format=%i %n` so each file prints a line. |
| `FileCounter` | Files copied: the larger of rsync's `xfr#` count and the number of `>f` lines minus one (a file's line appears as its copy starts). |
| `RateMeter` | Speed over the last 4 seconds, so MB/s follows what the copy is doing now. |
| `Worker.watch_used` | Moves the bar from the space used in the new SHARE while rsync is quiet (building its file list, copying big files). |
| `Worker.dry_run_files` | Counts the files pass 1 will copy (hard links once), for "X of Y files". |
| `Worker.fsck` | Turns `e2fsck -C` pass and position output into a progress bar. |
| `Bar` (terminal) | Draws the bar with percentage, MB/s and the file count. |

All copies (build, add, extract, backup, sync) report MB/s and "X of Y files".

---

## 15. Remembered choices

After a successful build, the choices are saved in `~/.config/batocera-to-ventoy/choices.json`, keyed by drive (`source_key()`):

| Key form | Used for |
|---|---|
| `uuid:<SHARE UUID>` | A drive (survives changes of device name). |
| `image:<path>` | `--from-image` builds. |
| `path:<folder>` | A SHARE folder chosen by hand. |

Each entry holds `selected`, `picks`, `sel` (`fav`, `col` and `sav` keys), `overrides`, `adds`, `spare`, `folder`, `name`, `verify`, `image` and `saved` (a Unix time). Only the last 20 drives are kept. **Forget** replaces the entry with `{"forgotten": true}`.

When choices are applied, systems no longer on the drive and additions no longer on the computer are skipped, and the user is told how many.

---

## 16. Notifications

Jobs of 30 seconds or longer (builds, checking the copy, adding and copying out, resizing, backing up, syncing) send a desktop notification through `notify-send` when they finish or fail. Jobs the user stopped don't notify. The browser tab's title also changes if the tab isn't visible (`flagTab`). The terminal interface notifies after a long build and rings the terminal bell.

---

## 17. The browser interface

### Server

- `gui_main()` starts a threaded `HTTPServer` on `127.0.0.1` at a random port, and opens `http://127.0.0.1:<port>/?t=<token>` in the user's browser.
- The token is 18 random bytes (`secrets.token_urlsafe`), new for each run.
- `GET /` returns the page only when the URL carries the token. Every `POST /api/<name>` must send the token in the `X-Token` header and a name matching `^\w+$`. Anything else gets 403.
- Responses carry `Cache-Control: no-store` and `X-Frame-Options: DENY`.
- The page pings every 4 seconds. The server shuts down after 3 minutes without a ping once the page has connected (15 minutes before the first contact). It never shuts down during a build, and stays up for up to 30 minutes while an image is open for editing.
- On shutdown, an open image is closed cleanly and anything mounted is released.

### Closing administrator access after inactivity

Administrator access closes after `IDLE_LOCK` seconds (`IDLE_MINUTES`, 15 minutes) without activity, and never while something is running.

- **Activity** is a click, key press, scroll, touch or typing on the page (listened for in the capture phase). Each ping sends `idle`, the milliseconds since the last one, and `api_ping` keeps `last_active`. The page's own automatic requests (pings, polling, the free-space refresh) don't count.
- **The check.** `gui_main`'s loop calls `WebApp.check_idle()` every 5 seconds. It does nothing unless the root session or an editor is open. While `running()` is true (a build or a background task, here or in the session through `_status`), `last_active` is moved to now, so the 15 minutes start again when the job finishes.
- **Closing.** The session is asked for what to keep (`_export`: the last build, a pending copy and the open image's path), then closed. An editor is closed cleanly (unmounted, checked, loop device released) and mounts are cleaned up. `locked` records whether a session was open and which image.
- **While closed**, `dispatch` refuses every request outside `USER_SIDE`. The next ping returns `locked: true`, and the page shows the 🔒 notice (`showLocked`), which says inactivity is the only reason and that nothing else happened.
- **Carrying on.** **Continue** shows `IDLE_TEXT` while `unlock` starts a new root session (the password prompt) and returns the kept state (`_import`). The page then reads the drive again without resetting any choice (`rescanKeep`) and refreshes the current step, or reopens the image in the same folder. Opening the image asks for its own password in edit-only use, with the explanation still on screen. If the password is cancelled, the notice comes back and access stays closed.
- **Testing.** The environment variable `B2V_IDLE_LOCK` shortens the timeout (10 seconds at least). It's read once at start-up.

### Background tasks

Long operations run through `WebApp.start_task(kind, fn)`. Only one task runs at a time. The page polls `/api/task` (`waitTask` in the page) for `running`, `progress`, `rate`, `files`, `text`, `stage`, `log`, `result` or `error`, and `notified`.

### API endpoints

All are `POST /api/<name>` with a JSON body. ✱ marks endpoints that start a background task.

| Endpoint | Purpose |
|---|---|
| `init` | App, version, distro, Python version, missing tools and install commands, launcher state, whether the root session is running, and the privacy and password texts. |
| `session` | Ask for the password and start the root session (waits for the prompt). |
| `install` ✱ | Install missing tools through pkexec. |
| `launcher` | Add the app-menu shortcut. |
| `drives` | Batocera drives found, and mounted partitions for choosing by hand. |
| `use_drive` ✱, `use_paths` ✱ | Open a drive (or the `--from-image` file), or a BATOCERA + SHARE pair chosen by hand, and scan SHARE. |
| `candidates` ✱ | Favourites, collection and saved games for the Extras step. |
| `titles` | All games in one system, for the picker. |
| `size` | Running image size for the pinned banner. |
| `files_list`, `files_search` | Files step listing and search, with what the earlier steps alone would do (`planned`). |
| `paths_info` | Check paths to add (exists, readable, size). |
| `pick_paths`, `pick_folder` | Native file and folder choosers. |
| `destinations`, `drives_now` | Places to save the image. |
| `estimate` | Size breakdown, free-space recommendation, destination check and collections summary. |
| `build` ✱ | Start the root worker and relay its events. |
| `cancel` | Cancel the build or the copy check. |
| `local_builds` | Images in the local build folder, finished (with where they're meant to go) or unfinished. |
| `copy_local` ✱ | Copy a locally built image to its drive (a retry, or a leftover from an earlier session). |
| `delete_local` | Delete a locally built image and its sidecar. |
| `verify_image` ✱ | Check the last image built in this session against the drive, and return the updated Done-page result. |
| `forget_choices` | Forget remembered choices for this drive. |
| `find_images` | Images on Ventoy drives (2 levels deep), in the home folder, and in Downloads and Desktop (1 level deep). |
| `open_image` ✱, `close_image` ✱ | Start or end an editing session. |
| `edit_list`, `edit_search`, `edit_mkdir`, `edit_delete` | Editor requests. |
| `edit_add` ✱, `edit_extract` ✱, `edit_backup` ✱, `edit_sync` ✱, `edit_resize` ✱ | Editor copies, with progress. |
| `edit_sync_preview`, `edit_resize_info`, `sync_drives`, `backup_default` | Information for the sync, resize and backup panels. |
| `edit_cancel` | Stop the running editor copy. |
| `open_folder` | Open a folder in the file manager. |
| `task`, `ping`, `quit` | Task polling, heartbeat (with `idle`, the time since the last click or key press; the reply says whether access was closed for inactivity), and quitting (refused during a build). |
| `unlock` | After the inactivity lock: ask for the password again, restore what was kept, and say whether to rescan or which image to reopen. |

### Pages

| Flow | Pages |
|---|---|
| Build | Welcome → Check → Drive → Systems → Extras → Files → Free space → Build (review) → Done |
| Edit | Welcome → Check → Open image → Edit |

- **Welcome page:** lists images left in the local build folder, with **Copy it to the drive** and **Delete it** (`showLeftovers`).
- **Free space step:** for a USB or Ventoy destination, a card offers building on this computer first (recommended when there's room, with the space needed and free) or directly on the drive (`renderWrite`). The recommendation applies until the user picks one.
- **Build step after a failed copy:** **Try copying again**, **Keep it for now** and **Delete it** (`copyFailed`, `copyLocal`); the footer button becomes **Build again from the start**.
- **Drive step:** **Use this device** first shows the privacy warning (`privacyOk`; once per session, Cancel focused), then explains why the password is needed while pkexec asks for it (`authorise`, which calls `session`). A cancelled prompt leaves the user on the Drive step with a message; nothing has been read.
- **Header:** the script version, and the Batocera version once a drive or image is open.
- **Pinned banners** (Systems, Extras and Files steps): the running image size, and the arcade warning when arcade games are chosen. Systems with the arcade flag show the explanation on hover or focus.
- **Remembered choices:** offered on the Systems step for a drive built from before.
- **Scroll stability:** ticking a box never moves the page. Lists redraw in place (`inPlace`), keeping the old rows, dimmed, until the new ones arrive. Changes in the pinned banners' height are offset (`steady`). Browser scroll anchoring is turned off, so the behaviour is the same in every browser.

---

## 18. The terminal interface

`tui_main()` asks whether to build or edit. Choosing **Build** as a normal user explains why the password is needed and restarts the terminal version as root (`tui_elevate`); `-o`, `--disk`, `--from-image` and `--no-colour` are passed on. A build follows the same steps as the browser, with the privacy warning (`tui_privacy`, default answer No) right after the drive is chosen and before anything is read:

1. Checking your system (`tui_check`)
2. Finding your Batocera drive (`tui_source`; `--disk` limits the choice to that disk, `--from-image` reads an image instead)
3. Choosing game systems (`tui_systems`, then `tui_pick_games` for single games)
4. Favourites, collections and saved games (`tui_extras`), followed by an optional check of individual files (`tui_files`)
5. Where to save the image (`tui_destination`; `-o` fills in the first answer)
6. Free space for saves and more (`tui_space`), then, for a USB or Ventoy destination, how to write it (`tui_write_mode`)
7. Building the image (`tui_build`), then the summary (`tui_report`): the status, every problem, an offer to check the copy if that was left off (`tui_verify`), and an offer to save the report

If the drive was built from before, the terminal offers the remembered choices after scanning. While a root worker runs, Ctrl+C asks it to stop and its messages keep being read (`StopOnCtrlC`), so a stopped copy still offers its choices and a stopped build still reports what was cleaned up.

### Files step commands (`tui_files`)

| Command | Action |
|---|---|
| *number* | Open that folder. |
| `t 1,3` | Tick or untick items. |
| `a PATH` | Add a file or folder from the computer here. |
| `r N` | Remove an addition. |
| `/text` | Search all folders. |
| `..` | Up one folder. |
| `u` | Undo all changes. |
| *Enter* | Done. |

Markers: `[x]` going in · `[-]` partly · `[ ]` left out · `[.]` folder only.

### Edit commands (`tui_edit`)

| Command | Action |
|---|---|
| *number* | Open that folder. |
| `..` | Up one folder. |
| `/text` | Search. |
| `add PATH…` | Add files or folders here. |
| `get 1,3 [FOLDER]` | Copy items to the computer. |
| `rm 1,3` | Delete items (offers a backup first if saves are involved). |
| `mkdir NAME` | New folder. |
| `backup` | Back up saves. |
| `sync` | Sync saves with a Batocera drive. |
| `resize` | Change the free space. |
| `q` | Close the image. |

Ctrl+C asks a running editor copy to stop cleanly (`tui_editor_call`). During a build, the worker receives the interrupt and cancels.

---

## 19. Security and safety

- **The password is never handled by the script.** pkexec, sudo or doas ask for it directly: once, before the drive is read (and once for an editing session started on its own). Nothing is stored or cached. The page explains beforehand why it's needed (`AUTH_TEXT`).
- **Inactivity timeout.** Administrator access closes after 15 minutes without a click or key press (`IDLE_LOCK`), and never while something is running. The password is then asked for again, with an explanation (`IDLE_TEXT`) that inactivity is the only reason. In the browser version the root session and any open image are closed (see *Closing administrator access after inactivity*). In the terminal version the question that was waiting is interrupted (`SIGALRM`), an open image is closed, and the password is checked again by sudo or doas, run as the user with cached credentials ignored (`sudo -k -v`, or `doas -L` then `doas true`). If it isn't given, the run stops (`IdleStopped`).
- **Reading and copying as root.** Some files on SHARE are only readable by Batocera's own account (root), such as `system/.ssh` or some save folders. The scan, Files step and build all run as root, so every file is seen, counted and copied, with its owner, permissions, ACLs and extended attributes unchanged (`rsync -aH --numeric-ids`, plus `-AX` on ext4, btrfs and xfs).
- **What stays with the user.** The page, the browser, file choosers, folder openers and the app-menu launcher run as the user, never as root.
- **Privacy warning.** Before anything is read, the user must accept a warning (`PRIVACY_TITLE`, `PRIVACY_POINTS`, `PRIVACY_TEXT`) that the image carries every setting from the drive, including Wi-Fi passwords, service logins, network, server and VPN settings, SSH keys and paired Bluetooth devices, and that anyone with the drive may be able to read them. Cancel has the focus, so pressing Enter by accident doesn't accept. It's shown once per session.
- **The local server** accepts connections only from the same computer, needs a random per-run token for every request, and refuses to be framed.
- **The source drive is read-only while building.** SHARE is mounted read-only (or read in place), BATOCERA is only read, and the build refuses outputs that aren't `.img` files or that are under `/dev`.
- **Full root access, on purpose.** The builder and editor work as root without limiting themselves to what the user's own account could read or write: any image can be opened, anything readable by root can be added, and copies, backups and syncs can go to any folder. A Ventoy drive is made to be carried between computers, and anyone who boots the image can already see every file through Batocera itself, so a narrower limit here would only get in the way. This is why the privacy warning (before building) and the Edit-page reminder (`EDIT_PRIVACY_NOTE`) matter. Folders and copies made for the user are given to them (`make_user_dir`, `makedirs_as_user`, `chown_tree`).
- **No escaping SHARE.** `safe_join()` refuses paths that would land outside the image's SHARE, through `..` or a link.
- **Saves are protected.**
  - A backup never overwrites another (`unique_path()`, zip mode `x`), and every zip is read back with `testzip`.
  - Sync never deletes anything, and keeps every replaced file.
  - A backup is offered before shrinking or deleting saves.
- **Loop devices hidden from the desktop.** udisks lists every loop device that holds a filesystem, so desktop device lists (Plasma's Disks & Devices, file managers, GNOME Disks) would otherwise show the image's SHARE partition as if it were a drive while it's being built or edited. `DesktopHide` writes a temporary udev rule, `/run/udev/rules.d/90-batocera-to-ventoy-<pid>.rules`, marking only this app's loop devices `UDISKS_IGNORE`, `UDISKS_AUTO=0` and `UDISKS_SYSTEM`. The rule matches the image file before attaching, so the device never appears, and then the device name. It's removed on detach. Files left by a run that crashed are removed by the next run, and `/run` is cleared at every restart anyway. Without udev (`udevadm`), nothing changes and the build works the same.
- **Clean failure.** On error or cancel, the unfinished image is removed and every mount and loop device is released (`Mounts.cleanup()`). Files that can't be read or copied don't fail the build: they're listed as problems on the Done page and in the report.
- **Integrity checks.** Each build ends with `e2fsck -n`, and an optional byte-for-byte check. Closing an edited image runs `e2fsck -n`. Resizing checks the filesystem first and puts the old layout back if writing the new one fails.

---

## 20. Files the script reads and writes

**Reads, on SHARE**

| Path | Used for |
|---|---|
| `system/batocera.conf` | Bezel sets, `updates.enabled` |
| `system/data.version` | Batocera version |
| `roms/<system>/gamelist.xml` | Names, favourites, media paths |
| `system/configs/emulationstation/collections/*.cfg` | Collections |
| `saves/<system>/…` | Saved games |

**Writes, on the computer**

| Path | Content |
|---|---|
| The chosen `.img` | The image |
| `~/.config/batocera-to-ventoy/choices.json` | Remembered choices |
| `~/.cache/batocera-to-ventoy/builds/<name>.img` and `.img.json` | An image built on this computer before being copied to a USB or Ventoy drive (removed once copied) |
| `<image>.partial` on the drive | The image while it's being copied there (renamed when complete, deleted if the copy fails) |
| `~/Batocera save backups/` (default; changeable) | Saves backups and sync folders |
| `~/.local/share/applications/batocera-ventoy-builder.desktop` | App-menu entry (optional) |
| `~/.local/share/batocera-ventoy-builder/batocera_to_img.py` | Copy of the script used by the app-menu entry |
| `/tmp/batocera-*` | Temporary mount points, removed afterwards |

---

## 21. Function reference

### Helpers

| Function | Purpose |
|---|---|
| `Fail` | Exception carrying a message for the user. |
| `Cancelled` | Exception for a user cancel. |
| `run(cmd, check, input_text)` | Run a command with `LC_ALL=C`; raise `Fail` on error if `check`. |
| `out(cmd)` | Run a command and return its stripped output. |
| `hs(n)` | Human-readable size (KB, MB, GB). |
| `real_user()` | The real user's `pwd` entry, even under sudo, doas or pkexec. |
| `expand_path(text)` | Clean a typed or dropped path: quotes, `file://`, `~`. |
| `distro_name()` | `PRETTY_NAME` from `/etc/os-release`. |
| `shlex_quote(s)` | Shell quoting for the pkexec install command line. |

### Dependencies and elevation

| Function | Purpose |
|---|---|
| `package_for(tool, mgr)` | Package name providing a tool for a package manager (for example `e2fsprogs-extra` for `dumpe2fs` and `resize2fs` on Alpine). |
| `missing_tools()` | Required tools that aren't installed. |
| `install_plan(missing)` | Install commands and a note, or advice when it can't install. |
| `elevate_prefix(gui)` | `pkexec`, `sudo` or `doas` prefix, or nothing when already root. |
| `run_install(cmds, gui)` | Run install commands as root. |

### Drives and sources

| Function | Purpose |
|---|---|
| `sysfs(node, attr)` | Read an integer from `/sys/class/block/<node>/<attr>` (partition start and size). |
| `lsblk_tree()` | The `lsblk` device tree as JSON. |
| `disk_of(node)` | The parent disk of a partition. |
| `storage_of(path)` | Whether a file is on a USB or removable drive, its model and filesystem type. |
| `detect_drives()` | Disks (and loop devices) with partitions labelled BATOCERA and SHARE. |
| `mounted_partitions()` | Mounted partitions, for choosing locations by hand. |
| `Source` | Where BATOCERA and SHARE come from; `share_start()` keeps SHARE's original start or uses the next 1 MiB boundary after BATOCERA; `boot_bytes()`; `worker_spec()`. |
| `check_sector_size(disk)` | Refuse disks without 512-byte sectors. |
| `source_from_drive(d)` | `Source` for a detected drive. |
| `source_from_paths(boot, share)` | `Source` for a mounted BATOCERA partition and a SHARE partition or folder chosen by hand, with checks. |
| `parse_dump(text)` | Parse `sfdisk -d` partition lines. |
| `source_from_image(path, mounts)` | `Source` for a Batocera `.img` (root): finds the partitions by label and mounts SHARE read-only. |
| `ensure_share_dir(src, mounts)` | Make sure SHARE is readable: use its mount point, mount with udisksctl, or mount read-only as root. |
| `Mounts` | Tracks temp folders, loop devices, mounts and an unfinished image; `loop()` and `unloop()` attach and detach a loop device; `cleanup()` releases them all. |
| `DesktopHide` | Keeps the app's loop devices out of the desktop's device lists with a temporary udev rule (`before`, `after`, `forget`, `tidy`); best-effort. |

### Configuration, version and bezels

| Function | Purpose |
|---|---|
| `read_conf(path)` | `key=value` settings, comments skipped. |
| `read_batocera_conf(share)` | `system/batocera.conf` as a dict. |
| `batocera_version(share)` | Version from `system/data.version`. |
| `find_bezel_folders(share, systems)` | Per-system bezel folders from `batocera.conf` and the drive (section 9). |
| `per_system(scan)` | The bezel folders found. |
| `bezel_summary(scan)` | One line describing them. |
| `is_system_sub(folder, name, systems)` | Whether a subfolder belongs to a game system. |

### Scanning and rules

| Function | Purpose |
|---|---|
| `scan_share(root, progress)` | Measure SHARE (section 6). |
| `systems_summary(scan)` | Each system's size, game count, bezel bytes and arcade flag. |
| `extras_for(scan, selected)` | Bezel folders of the selected systems. |
| `rsync_glob_escape(name)` | Escape rsync wildcard characters. |
| `rsync_filters(selected, scan)` | Pass-1 rules (section 5). |

### Games

| Function | Purpose |
|---|---|
| `is_true(text)` | Whether a game-list value means true. |
| `norm_game_path(text, system)` | A game-list path as a path inside the system folder, or `None`. |
| `share_path(text, system)` | A game-list path as a path from SHARE's root, wherever it points, or `None` if it's outside SHARE. |
| `resolve_ref(scan, path)` | The real spelling of a referenced file in a ROM or per-system bezel folder, or `None` if it's missing or always copied anyway. |
| `media_refs(scan, system, el)` | Files one game-list entry points to (artwork, videos, manuals and so on), wherever they are. |
| `gamelist_refs(scan, system)` | Every file a system's whole game list points to (cached). |
| `pass1_copies(scan, sel, path)` | Whether the folder rules already copy a path. |
| `extra_files(scan, selected, games)` | The pass-2 file list: picked games' files plus whole systems' outside references, minus anything pass 1 copies. |
| `title_stem(stem)` | Name without disc or track markers. |
| `is_media(system, rel, ext)` | Whether a file is artwork or video rather than a game. |
| `SystemIndex` | Lookup tables and game grouping for one system; `game_key`, `title_count`, `listed`, `bios_files`, `find`, `under`. |
| `title_id(system, key)` | One id per game, shared by the picker and Extras. |
| `system_titles(scan, share, system)` | Every game in a system with its files (cached). |
| `system_index(scan, system)` | Cached `SystemIndex`. |
| `load_gamelist(share, system)` | Parse `gamelist.xml`, returning `(root, error)`. |
| `read_text(path, limit)` | Read up to 1 MiB of text. |
| `linked_files(share, system, rel)` | Files a `.cue`, `.gdi` or `.m3u` refers to. |
| `collect_game_files(…)` | Every file a game needs (section 7). |
| `file_size(scan, path)` | Size of a scanned file, from the index. |

### Collections, extras and game lists

| Function | Purpose |
|---|---|
| `collection_path(line)` | A collection line as a path from SHARE's root. |
| `read_collections(share)` | All collections and their entries. |
| `trim_collections(share, in_image, untouched)` | Trimmed texts, dropped files and a summary. |
| `collections_plan(share, selected, files, view)` | `trim_collections` for the current choices. |
| `classify_saves(files)` | Save states with screenshots vs other save files. |
| `match_save(name, romnames)` | The game a save file belongs to. |
| `find_candidates(scan, share, selected)` | Favourites, collection and saved games, merged per title (section 8). |
| `indent_xml(elem)` | Tidy indentation for written game lists. |
| `build_gamelists(scan, share, games)` | Trimmed `gamelist.xml` files for partly included systems. |

### Sizes and the plan

| Function | Purpose |
|---|---|
| `selection_totals(scan, selected, games)` | Bytes and files for whole systems, plus the extra game files. |
| `update_room(src, scan)` | Space for a Batocera update, or `None` if updates are off. |
| `issue(level, stage, text, detail)` | One problem for the summary. |
| `known_problems(scan, share, selected, games)` | Problems found before copying. |
| `verify_issues(v)` | Problems from a copy check. |
| `report_context(label, scan, selected, games, plan, view)` | What was chosen, for the summary. |
| `build_report(ctx, result)` | The Done page's status, problems, sections and plain-text report. |
| `written_note(v)` | Explains files the copy check doesn't compare. |
| `recommend_space(scan, systems, src)` | Recommended free space and its parts (section 11). |
| `layout(src, bytes, count, spare)` | Image size and inode count. |
| `estimate(…)` | Full size estimate including Files-step changes. |
| `make_plan(…)` | The worker's plan (section 5). |

### Files step and file utilities

| Function | Purpose |
|---|---|
| `clean_rel(path)` | A safe path relative to SHARE, or `None`. |
| `count_files(path)` | Regular files under a path, links not followed. |
| `_stat_isreg(mode)` | Whether a `stat` mode is a regular file. |
| `tree_size(path)` | Bytes and file count under a path. |
| `RateMeter` | Speed over a 4-second window. |
| `rsync_live_args()` | Live-output rsync options (cached). |
| `FileCounter` | Files-copied counter from rsync output. |
| `PlanView` | What goes into the image, with the user's changes (section 10). |

### Destinations, Ventoy and launcher

| Function | Purpose |
|---|---|
| `mount_of(path)` | Device, mount point and filesystem type of a path. |
| `ventoy_root(folder)` | The Ventoy data partition's mount point if the folder is on one. |
| `ventoy_details()`, `ventoy_drives()` | Connected Ventoy data partitions. |
| `destinations(src)` | Places to save the image. |
| `home_ventoy()`, `default_folder(src, remembered)` | `~/Ventoy`, and the default save folder (section 12). |
| `check_destination(path, src)` | Validate a save location (section 12); notes whether its folder will be created, and the space an existing image of the same name takes (`old_bytes`). |
| `file_bytes(path)`, `room_for(free, size, old)`, `replace_notes(name, both_fit)` | The space a file takes on its drive, the one fit rule (with `SPACE_MARGIN`), and what happens to a replaced image in each write mode. |
| `missing_drive(folder)`, `DriveMissing` | Spot a folder whose drive isn't mounted, which must not be created. |
| `existing_parent(path)` | The nearest folder above a path that exists. |
| `launcher_paths()`, `launcher_installed()`, `install_launcher()` | App-menu entry and script copy in `~/.local/share`. |

### Build worker

| Function | Purpose |
|---|---|
| `Worker.check()` | Raise `Cancelled` if a cancel was requested. |
| `Worker.cancel()` | Request a cancel and stop rsync. |
| `Worker.progress()`, `Worker.reset_progress()` | Throttled progress events with rate and file count. |
| `Worker.dry_run_files()` | Count the files rsync will copy. |
| `Worker.unmount_all(node)` | Unmount every mount of a partition. |
| `Worker.open_share()` | Open the source SHARE read-only. |
| `Worker.copy_boot(total)` | Copy the boot area into the output. |
| `Worker.partition()` | Write the new partition table. |
| `Worker.mkfs()` | Format the new SHARE. |
| `Worker.watch_used()` | Progress from used space. |
| `Worker.rsync_base()`, `rsync_run()`, `rsync_run_plain()`, `_rsync()` | rsync commands with live progress and error capture. |
| `Worker.fsck(dev)` | `e2fsck -n` with progress. |
| `Worker.build()` | The whole build (section 5). |
| `Worker.verify()` | Byte-for-byte copy check. |
| `Worker.verify_only()` | Check-only mode: compare an existing image with the drive. |
| `Worker.extend(path, size)` | Grow the image to full size, writing the empty space with progress where the filesystem can't skip it. |
| `Worker.write_sidecar(local, final)` | Record where a locally built image is meant to go. |
| `Worker.copy_image(src, dst, verify, n, of)` | Copy a finished image to the drive safely (via `.partial`), optionally checking it; reports `copy_failed` on failure. |
| `Worker.copy_only()` | Copy-only mode, for retries. |
| `Worker.add_issue()` | Record a problem for the summary, and show the first 30 in the log. |
| `Worker.rsync_problems()` | Turn rsync's code 23 and 24 error lines into problems. |
| `worker_main()` | Root worker entry point. |
| `WorkerRun` | Front-end side: start with elevation, send the plan, read events, cancel. |
| `RootSession` | Browser version: start the root session (one password prompt), forward requests (`call`), check it's `alive`, `close` it. |
| `session_main()` | The root session's entry point and request loop. |
| `stop_group(proc)` | Stop a process group (TERM, then KILL). |

### Working as root for the user

| Function | Purpose |
|---|---|
| `user_groups(uid)` | The user's group ids. |
| `chown_tree(path, uid, gid)` | Give a tree to the user (links not followed). |
| `make_user_dir(path, uid, gids, gid)` | Create a folder (anywhere, as root), giving new folders to the user. |
| `unique_path(path)` | A name that doesn't exist yet: `name (2).zip` and so on. |
| `zip_folder(src, zpath, arcroot, …)` | Zip a folder, read it back, and remove it on failure. |
| `safe_join(root, rel)` | Join a path, refusing to leave `root`. |

### Image editor

| Function | Purpose |
|---|---|
| `find_partition(path, label)`, `find_share_partition(path)` | Locate a labelled partition inside an image. |
| `Editor.open()`, `attach()`, `detach()` | Permission checks, loop-attach and mount SHARE. |
| `Editor.info()` | Image details and free space. |
| `Editor.fs_geometry()`, `overhead()`, `min_fs_bytes()` | Filesystem size, metadata overhead and minimum size. |
| `Editor.share_is_last()` | Whether SHARE is the last partition. |
| `Editor.op_resize_info()`, `op_resize()` | Resizing (section 13). |
| `Editor.entry_path(rel)` | Path of an entry inside SHARE, links not followed. |
| `Editor.op_list()`, `op_search()`, `op_mkdir()`, `op_delete()` | File operations. |
| `Editor.copy()` | rsync with progress, rate and file count; cancellable. |
| `Editor.op_add()`, `op_extract()` | Copy in and out. |
| `Editor.user_gid()`, `zip_saves()`, `op_backup()` | Saves backup. |
| `Editor.drive_share()`, `release_drive()` | Open and release a Batocera drive's SHARE read-write. |
| `Editor.sync_dry()`, `op_sync_preview()`, `op_sync()` | Saves sync (section 13). |
| `Editor.close()` | Unmount, check and detach. |
| `editor_main()` | Root editor entry point and request loop. |
| `EditorRun` | Front-end side: `wait_ready`, `call`, `cancel`, `close`, and `reopen` (close the image and open it again in a new editor, used after the inactivity lock). Each reader thread is bound to its own editor process, so a replaced editor finishing can't mark the new one closed. |

### Terminal interface

| Function | Purpose |
|---|---|
| `paint()`, `bold()` … `magenta()` | Colours (off with `--no-colour`, `NO_COLOR`, `TERM=dumb`, or no terminal). |
| `ok()`, `bad()`, `warn()`, `info()`, `hint()` | Message lines. |
| `width()`, `step()` | Layout and step headings. |
| `ask()`, `yes()`, `choose()` | Prompts, yes/no and numbered menus. |
| `word_completer()`, `path_completer()` | Tab completion. |
| `Bar` | Progress bar. |
| `welcome_tui()`, `tui_check()`, `tui_source()` | Opening steps. |
| `show_systems()`, `pick_names()`, `tui_systems()` | Choosing systems. |
| `tui_tags()`, `tui_show_group()`, `parse_numbers()`, `tui_group()` | Game lists and selection. |
| `tui_pick_games()`, `tui_extras()` | Single games and extras. |
| `tui_art_note()` | Explains where picked games' artwork comes from (shown once per run). |
| `games_from_keys()` | Rebuild game entries from remembered keys. |
| `tui_files()` | Files step. |
| `tui_destination()`, `tui_space()`, `tui_build()` | Saving, free space and build. |
| `tui_editor_call()`, `tui_backup()`, `tui_offer_backup()`, `tui_sync()`, `tui_edit()` | Editing. |
| `tui_report()`, `tui_verify()` | The summary after a build, and checking the copy afterwards. |
| `tui_write_mode(dest, est)` | Ask whether to build on this computer first or directly on the drive. |
| `tui_copy_local()`, `tui_copy_failed()`, `tui_leftovers()` | Copying a local build to its drive, the choices after a failed copy, and images left from earlier. |
| `tui_build_event()`, `StopOnCtrlC` | Handling the build worker's messages, and Ctrl+C while a worker runs. |
| `tui_main()` | Terminal entry point. |
| `tui_elevate(args)` | Explain the password, then restart the terminal version as root to build. |
| `tui_privacy()` | The privacy warning before the drive is read; returns whether to carry on. |
| `TUI_IDLE`, `IdleTimeout`, `_idle_alarm()` | The terminal's inactivity timer: on while a password has been used (running as root through sudo or doas, or an image open). `ask()` sets a `SIGALRM` for `IDLE_LOCK` seconds only while waiting for an answer, so it never fires during a job. |
| `tui_idle_unlock()` | The 🔒 notice, the `lock` and `unlock` hooks (the editor closes the image and reopens it with `EditorRun.reopen()`), and the password check; the waiting question is then asked again. |
| `tui_password_again()` | Check the password again with sudo or doas as the person (not root), ignoring cached credentials. True if it was right, or if no password was used. |
| `IdleStopped` | Raised when the password isn't given again; not a `Fail`, so no retry loop can swallow it. Each flow catches it, cleans up and stops. |

### Shared services

| Function | Purpose |
|---|---|
| `find_images()` | Batocera-sized `.img` files (over 64 MiB) on Ventoy drives, in the home folder, `~/Ventoy`, Downloads and Desktop: Ventoy drives first, newest first, up to 50. |
| `notify(title, body)` | Desktop notification (sent as the person when running as root). |
| `makedirs_as_user(folder)` | Create folders, giving any new ones to the person when running as root. |
| `sparse_ok(folder)` | Whether the folder's filesystem stores empty space for free. |
| `drop_caches(*paths)` | Forget cached copies, so a check reads the disk. |
| `local_build_dir()`, `local_room()` | The local build folder, and the space a local build needs and has. |
| `local_builds()`, `in_local_builds()`, `remove_local_build()` | Images in the local build folder, a safety check for paths, and removing an image with its sidecar. |
| `choices_file()`, `source_key()`, `load_choices()`, `save_choices()` | Remembered choices (section 15). |
| `default_backup_dir()` | `~/Batocera save backups`. |

### Browser interface (Python)

| Function | Purpose |
|---|---|
| `WebApp` | State and API handlers (`api_*`, section 17). |
| `WebApp.dispatch()` | Run a request here, or forward it to the root session. |
| `WebApp.api_session()` | Ask for the password and start the root session. |
| `WebApp.busy()` | Whether anything is running or open, here or in the session. |
| `WebApp.running()` | Whether a job is running (a build or background task), here or in the session. |
| `WebApp.check_idle()` | Close administrator access after `IDLE_LOCK` seconds without activity, unless something is running. |
| `WebApp.api_unlock()` | Carry on after the inactivity lock: a new root session and the kept state. |
| `api__export()`, `api__import()` | Session side: what to keep across the inactivity lock (last build, pending copy, open image). |
| `WebApp.start_task()`, `update()` | Background tasks and their status. |
| `WebApp.scan_job()` | Open a source and scan it. |
| `WebApp.chosen()` | Resolve the page's choices into systems and game entries. |
| `WebApp.view()` | `PlanView` for Files-step changes. |
| `WebApp.edit_copy_job()` | Relay an editor copy's progress into a task. |
| `WebApp.sync_spec()` | Turn the page's drive choice into `{dev}` or `{path}` for the editor. |
| `WebApp.need_scan()`, `need_editor()` | Guards. |
| `_Server`, `make_handler(app)` | Threaded HTTP server and request handler. |
| `open_browser(url)` | Open the page as the user. |
| `gui_main(args)` | Start the server, open the page, watch the heartbeat, shut down cleanly. |
| `launch_in_terminal()` | Run the terminal interface in a terminal window. |
| `main()` | Command-line entry point. |

### Browser interface (page JavaScript)

| Area | Functions |
|---|---|
| Privacy and password | `privacyOk`, `authorise` |
| Inactivity | `lastAct` (activity listeners), `showLocked`, `unlock`, `rescanKeep` (read the drive again, keeping every choice) |
| Core | `api`, `waitTask`, `toast`, `show`, `foot`, `setFlow`, `boot`, `setVer`, `flagTab`, `closeApp`, `speed`, `gb`, `pl`, `esc` |
| Pinned banners | `pins`, `pinsNow`, `steady`, `updateSize`, `arcadeNow`, `arcFlag` |
| Check and drive | `goCheck`, `addLauncher`, `goDrive`, `scanDrives`, `useDrive`, `manualReady` |
| Systems and picker | `renderSys`, `sysBytes`, `selected`, `picks`, `pickTotal`, `openPicker`, `renderPicker`, `pkFiltered`, `pkSummary`, `closePicker` |
| Remembered choices | `renderRemember`, `applyRemembered` |
| Extras | `goExtras`, `renderExtras`, `refreshGroups`, `groupCard`, `gameRow`, `inc`, `lockReason`, `chosenGames`, `lockedGames` |
| Files step | `goFiles`, `listFiles`, `searchFiles`, `refreshFiles`, `fileRows`, `bindFileRows`, `openFolder`, `filterRows`, `toggleFile`, `editedInside`, `ancestorOverride`, `addToPlan`, `filesAdd`, `pickPaths`, `crumbs`, `inPlace` |
| Editing | `goOpenImg`, `openImage`, `editSpace`, `listEdit`, `searchEdit`, `refreshEdit`, `editRows`, `bindEditRows`, `openEditFolder`, `visibleEditPaths`, `editSel`, `editCopy`, `editAdd`, `editAddPick`, `closeImage` |
| Saves | `ask`, `backupDest`, `backupSaves`, `offerBackup`, `openPanel`, `loadSyncDrives`, `renderSyncPlan`, `runSync` |
| Resize | `rsPlan`, `rsPreview` |
| Free space and build | `goSpace`, `renderPlaces`, `placesSig`, `recheckDrives`, `spaceRecheck`, `markPlace`, `payload`, `requestEstimate`, `goReview`, `reviewAction` |
| Done page | `showDone`, `saveReport`, `verifyNow` |
| Writing to USB and Ventoy drives | `renderWrite`, `copyFailed`, `copyLocal`, `showLeftovers` |

---

## 22. Constants

| Constant | Meaning |
|---|---|
| `VERSION` | `"0.1"` |
| `USER_FOLDERS` | `saves`, `screenshots`, `recordings`: counted as user data. |
| `HEAVY`, `MEDIUM` | Systems that add 10 GB or 2 GB to the free-space recommendation. |
| `MEDIA_EXT`, `MEDIA_DIRS` | File types and folder names treated as artwork or media. |
| `ROM_MEDIA_EXT` | Per-system exceptions: `pico8` `.png` files are games. |
| `ARCADE` | Systems treated as arcade (BIOS and parent handling, warning). |
| `ARCADE_BIOS` | Known BIOS and device set names. |
| `ARCADE_WARNING` | Text explaining arcade set dependencies. |
| `BEZEL_KEY` | Pattern for `…bezel` keys in `batocera.conf`. |
| `COLLECTIONS_DIR` | `system/configs/emulationstation/collections` |
| `DISC_MARK`, `REP_ORDER` | Disc and track markers; representative file order. |
| `GPT_LINUX` | Partition type GUID for the new SHARE on GPT disks (`83` on MBR). |
| `SPLASH_NOTE` | Text explaining a possible low-resolution first splash screen. |
| `PRIVACY_TITLE`, `PRIVACY_POINTS`, `PRIVACY_TEXT` | The privacy warning shown before the drive is read. |
| `AUTH_TEXT` | Why the password is needed. |
| `IDLE_MINUTES`, `IDLE_LOCK` | Minutes, and seconds, without activity, with nothing running, before administrator access closes: 15 minutes (`B2V_IDLE_LOCK` shortens it for testing, to 10 seconds at least). |
| `IDLE_TEXT` | Why the password is asked for again after inactivity. |
| `SPACE_MARGIN` | Room left spare on the drive beyond the image itself (64 MiB), in every fit check. |
| `EDIT_PRIVACY_NOTE` | The reminder shown when an image opens for editing. |
| `USER_SIDE` | API requests that always run in the user's own process. |
| `NOTIFY` | Notification titles and texts per job type. |
| `LAUNCHER_NAME` | `batocera-ventoy-builder` |
| `REQUIRED`, `UTIL_LINUX`, `E2FS`, `MANAGERS` | Tools and package managers. |
| `PAGE` | The complete browser page (HTML, CSS and JavaScript). |

---

## 23. Known limitations

- **Linux only**, and source disks need 512-byte sectors.
- **Booting with both drives connected.** The image shares partition labels (and, for ext4, the SHARE UUID) with the original, so the original drive must be unplugged before booting the image.
- **Low-resolution first splash.** On some setups (for example started from Ventoy, or on PCs booting in legacy BIOS mode) the first Batocera splash may look low-res. It's cosmetic: from the boot video onwards Batocera uses its own drivers, and nothing else is affected.
- **Arcade dependencies.** Arcade set dependencies (parents, BIOS and device files) are detected by name and by game-list membership, not by reading MAME or FinalBurn Neo data files. Split or merged sets may need extra files added on the Files step.
- **Resizing** needs SHARE to be the last partition.
- **Free space doesn't grow by itself.** Batocera can't enlarge the image, so space is set when building and changed later with **Resize image**.
- **Password prompts in the browser interface** need pkexec; without it, use `--terminal`.
- **`--from-image` builds** need the terminal interface run as root.
- **Power loss or a crash during a copy or a direct build** can leave a `.partial` file or an unfinished image on the drive, which the app can't clean up afterwards. Delete it with a file manager. Unfinished local builds are found and offered for deletion.
- **Images on USB drives** can be edited where they are, but big jobs are much quicker on a local copy, which the user makes themselves.
